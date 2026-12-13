from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from . import test_agents
from .agent_services import lease, recover
from .models import Event, FileRecord, Item


class SectionsFifteenToEighteenTests(TestCase):
    """Executable evidence for logging, compatibility routes and 64-bit files."""

    setUp = test_agents.AgentTests.setUp

    def auth(self):
        return {'HTTP_AUTHORIZATION': 'Bearer secret'}

    def register(self, version='0.8.0'):
        return self.client.post('/api/workers/register', {
            'worker_id': self.worker.pk,
            'storage_path': '/data',
            'agent_info': {'version': version, 'protocol': 3, 'metrics': {}},
        }, content_type='application/json', **self.auth())

    def test_events_persist_normalized_mandatory_context(self):
        chunk = lease(self.worker.pk)
        event = Event.objects.create(job=self.job, action='agent_attempt', details={
            'worker_id': self.worker.pk, 'chunk_id': chunk.pk, 'external_id': 0,
            'state': 'failed', 'error_code': 'NETWORK_TIMEOUT'})
        event.refresh_from_db()
        self.assertEqual((event.level, event.component, event.result),
                         ('ERROR', 'agent', 'failed'))
        self.assertEqual((event.worker_id, event.chunk_id, event.external_id),
                         (self.worker.pk, chunk.pk, 0))

    def test_proposed_registration_and_terminal_routes(self):
        response = self.register()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['protocol'], 3)
        leased = self.client.post(f'/api/workers/{self.worker.pk}/lease', {},
                                  content_type='application/json', **self.auth()).json()['chunk']
        base = {'chunk_id': leased['id'], 'attempt': leased['attempt']}
        response = self.client.post(f'/api/workers/{self.worker.pk}/progress', {
            **base, 'activity': [{'external_id': 0, 'status': 'checking',
                                  'bytes': 0, 'attempt': 1}]},
            content_type='application/json', **self.auth())
        self.assertEqual(response.status_code, 200)
        response = self.client.post(f'/api/workers/{self.worker.pk}/complete', {
            **base, 'result': {'external_id': 0, 'status': 'completed',
                'file_info': {'local_path': '/data/0/video.mp4', 'size': 123,
                              'sha256': 'a' * 64, 'mime_type': 'video/mp4'}}},
            content_type='application/json', **self.auth())
        self.assertEqual(response.status_code, 200)
        response = self.client.post(f'/api/workers/{self.worker.pk}/fail', {
            **base, 'results': [{'external_id': 1, 'status': 'failed',
                                 'error_code': 'NETWORK_TIMEOUT'}]},
            content_type='application/json', **self.auth())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(Item.objects.values_list('status', flat=True)), {'completed', 'failed'})

    def test_compatibility_routes_reject_wrong_terminal_status_and_token(self):
        self.assertEqual(self.client.post('/api/workers/register', {
            'worker_id': self.worker.pk, 'storage_path': '/data',
            'agent_info': {'version': '0.8.0', 'protocol': 3, 'metrics': {}}},
            content_type='application/json',
            HTTP_AUTHORIZATION='Bearer wrong').status_code, 401)
        self.register()
        chunk = lease(self.worker.pk)
        response = self.client.post(f'/api/workers/{self.worker.pk}/complete', {
            'chunk_id': chunk.pk, 'attempt': chunk.attempt,
            'result': {'external_id': 0, 'status': 'failed'}},
            content_type='application/json', **self.auth())
        self.assertEqual(response.status_code, 400)

    def test_previous_protocol_three_agent_version_remains_compatible(self):
        self.assertEqual(self.register('0.6.0').status_code, 200)
        response = self.client.post(f'/api/workers/{self.worker.pk}/lease', {},
                                    content_type='application/json', **self.auth())
        self.assertIsNotNone(response.json()['chunk'])

    def test_file_metadata_larger_than_four_gib_is_preserved(self):
        self.register()
        chunk = lease(self.worker.pk)
        size = 5 * 1024 ** 3 + 17
        response = self.client.post(f'/api/workers/{self.worker.pk}/complete', {
            'chunk_id': chunk.pk, 'attempt': chunk.attempt,
            'result': {'external_id': 0, 'status': 'completed',
                'file_info': {'local_path': '/data/0/video.mp4', 'size': size,
                              'sha256': 'b' * 64, 'mime_type': 'video/mp4'}}},
            content_type='application/json', **self.auth())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(FileRecord.objects.get().size, size)

    def test_expired_block_is_reassigned_without_losing_confirmed_result(self):
        chunk = lease(self.worker.pk)
        from .agent_services import report
        report(self.worker.pk, {'chunk_id': chunk.pk, 'attempt': chunk.attempt,
            'results': [{'external_id': 0, 'status': 'not_found'}]})
        chunk.refresh_from_db()
        chunk.lease_expires_at = timezone.now() - timedelta(seconds=1)
        chunk.save(update_fields=['lease_expires_at'])
        recover(self.job)
        reassigned = lease(self.other.pk)
        self.assertEqual(reassigned.pk, chunk.pk)
        self.assertEqual(reassigned.next_id, 1)
        self.assertTrue(Item.objects.filter(job=self.job, external_id=0).exists())

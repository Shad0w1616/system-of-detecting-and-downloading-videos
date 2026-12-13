import uuid
from datetime import timedelta
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.utils import timezone
from . import test_agents
from .agent_services import lease, recover
from .attempt_events import receive
from .models import AttemptReceipt
from django.contrib.auth.models import Permission


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class AttemptEventTests(TestCase):
    setUp = test_agents.AgentTests.setUp

    def test_extended_states_and_cancelled_result_are_idempotent(self):
        from .services import transition_job
        chunk = lease(self.worker.pk)
        entries = [{'event_id': str(uuid.uuid4()), 'at': timezone.now().isoformat(),
            'chunk_id': chunk.pk, 'lease_attempt': chunk.attempt, 'external_id': 0,
            'number': 1, 'state': state, 'error_code': ''}
            for state in ('checking', 'found', 'download_queued', 'downloading', 'rate_limited', 'retry_wait')]
        receive(self.worker.pk, {'events': entries})
        self.assertEqual(self.job.items.count(), 0)
        transition_job(self.job.pk, 'stop', self.user)
        cancelled = {**entries[-1], 'event_id': str(uuid.uuid4()), 'state': 'cancelled', 'error_code': 'USER_STOP'}
        receive(self.worker.pk, {'events': [cancelled]})
        receive(self.worker.pk, {'events': [cancelled]})
        self.assertEqual(self.job.items.get().status, 'cancelled')
        self.user.user_permissions.add(Permission.objects.get(codename='view_job'))
        self.client.force_login(self.user)
        response = self.client.get(f'/jobs/{self.job.pk}/history/?state=found')
        self.assertContains(response, 'Найдено')
        self.assertEqual(len(response.context['page']), 1)

    def test_skipped_result_preserves_existing_file(self):
        from .agent_services import report
        chunk = lease(self.worker.pk)
        info = {'local_path': '/data/0/video.mp4', 'size': 123, 'sha256': 'a' * 64, 'mime_type': 'video/mp4'}
        result = {'external_id': 0, 'status': 'skipped', 'error_code': 'ALREADY_DOWNLOADED', 'file_info': info}
        report(self.worker.pk, {'chunk_id': chunk.pk, 'attempt': chunk.attempt, 'results': [result]})
        self.assertEqual(self.job.items.get().file_info, info)

    def test_stop_resolves_offline_interruption_without_overwriting_results(self):
        from .services import transition_job
        from .agent_services import report
        chunk = lease(self.worker.pk)
        report(self.worker.pk, {'chunk_id': chunk.pk, 'attempt': chunk.attempt,
                              'results': [{'external_id': 0, 'status': 'not_found'}]})
        transition_job(self.job.pk, 'stop', self.user)
        entries = [{'event_id': str(uuid.uuid4()), 'at': timezone.now().isoformat(),
            'chunk_id': chunk.pk, 'lease_attempt': chunk.attempt, 'external_id': identifier,
            'number': 1, 'state': 'interrupted', 'error_code': 'AGENT_RESTART'} for identifier in (0, 1)]
        receive(self.worker.pk, {'events': entries})
        self.assertEqual(self.job.items.get(external_id=0).status, 'not_found')
        self.assertEqual(self.job.items.get(external_id=1).status, 'cancelled')
        self.assertEqual(report(self.worker.pk, {'chunk_id': chunk.pk, 'attempt': chunk.attempt})['command'], 'stop')
        self.assertEqual(report(self.worker.pk, {'chunk_id': chunk.pk, 'attempt': chunk.attempt})['reason'], 'USER_STOP')

    def test_intermediate_activity_is_exposed_by_api(self):
        from .agent_services import report
        chunk = lease(self.worker.pk)
        self.user.user_permissions.add(Permission.objects.get(codename='view_job'))
        self.client.force_login(self.user)
        for state in ('found', 'rate_limited'):
            report(self.worker.pk, {'chunk_id': chunk.pk, 'attempt': chunk.attempt,
                'activity': [{'external_id': 0, 'status': state, 'bytes': 0, 'attempt': 1}]})
            self.assertEqual(self.client.get(f'/api/jobs/{self.job.pk}').json()['activity'][0]['status'], state)

    def test_replay_after_reassignment_is_idempotent_and_owner_checked(self):
        chunk = lease(self.worker.pk)
        data = {'events': [{'event_id': str(uuid.uuid4()), 'at': timezone.now().isoformat(),
            'chunk_id': chunk.pk, 'lease_attempt': 1, 'external_id': 0,
            'number': 1, 'state': 'interrupted', 'error_code': 'AGENT_RESTART'}]}
        chunk.lease_expires_at = timezone.now() - timedelta(seconds=1)
        chunk.save()
        self.job.refresh_from_db()
        recover(self.job)
        lease(self.other.pk)
        with self.assertRaises(ValidationError):
            receive(self.other.pk, data)
        self.assertEqual(receive(self.worker.pk, data), {'accepted': 1})
        receive(self.worker.pk, data)
        self.assertEqual(AttemptReceipt.objects.count(), 1)
        self.assertEqual(self.job.items.count(), 0)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(f'/jobs/{self.job.pk}/history/').status_code, 403)
        self.user.user_permissions.add(Permission.objects.get(codename='view_job'))
        self.assertContains(self.client.get(f'/jobs/{self.job.pk}/history/?id=0'), 'AGENT_RESTART')
        self.assertNotContains(self.client.get(f'/jobs/{self.job.pk}/history/?id=99'), 'AGENT_RESTART')

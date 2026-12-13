from datetime import timedelta
from django.test import TestCase, override_settings
from django.utils import timezone
from django.core.exceptions import ValidationError
from . import test_agents
from .agent_services import lease, report
from .job_config import validate_options
from .rate_services import permit
from .models import RequestBudget


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class ConfigTests(TestCase):
    setUp = test_agents.AgentTests.setUp
    def test_limits_and_expiry(self):
        self.job.refresh_from_db()
        self.job.options = {'max_ids': 1, 'max_seconds': 1}
        self.job.save()
        chunk = lease(self.worker.pk)
        self.assertEqual(chunk.range_end, 0)
        self.job.started_at = timezone.now() - timedelta(seconds=2)
        self.job.save()
        self.assertEqual(report(self.worker.pk, {'chunk_id': chunk.pk, 'attempt': 1})['command'], 'stop')
        self.job.refresh_from_db()
        self.assertEqual(self.job.status, 'stopped')

    def test_shared_admission_and_cooldown(self):
        chunk = lease(self.worker.pk)
        data = {'chunk_id': chunk.pk, 'attempt': chunk.attempt}
        self.assertTrue(permit(self.worker.pk, data)['allowed'])
        self.assertFalse(permit(self.worker.pk, data)['allowed'])
        permit(self.worker.pk, {**data, 'limited_seconds': 30})
        self.assertGreater(permit(self.worker.pk, data)['wait_seconds'], 29)

    def test_config_strict_types(self):
        for options in [{'threads': True}, {'max_retries': -1}, {'unknown': 1}, {'page_rate_rps': 0}]:
            with self.assertRaises(ValidationError):
                validate_options(options)

from datetime import timedelta
from django.contrib.auth.models import Permission
from django.test import TestCase, override_settings
from django.utils import timezone
from . import test_agents
from .models import Event


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class LogSearchTests(TestCase):
    setUp = test_agents.AgentTests.setUp

    def login(self):
        self.user.user_permissions.add(Permission.objects.get(codename='view_job', content_type__app_label='API'))
        self.client.force_login(self.user)

    def event(self, **details):
        return Event.objects.create(job=self.job, action='agent_attempt', details={
            'worker_id': self.worker.pk, 'external_id': 0, 'state': 'failed',
            'error_code': 'DNS_RESOLUTION_FAILED', **details})

    def test_permissions(self):
        self.assertEqual(self.client.get('/logs/').status_code, 302)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get('/logs/').status_code, 403)
        self.login()
        self.assertEqual(self.client.get('/logs/').status_code, 200)

    def test_combined_filters_include_zero_id_and_time(self):
        self.login()
        wanted = self.event()
        self.event(worker_id=self.other.pk)
        self.event(external_id=1)
        self.event(state='completed', error_code='')
        old = self.event()
        Event.objects.filter(pk=old.pk).update(created_at=timezone.now()-timedelta(days=2))
        response = self.client.get('/logs/', {'job': self.job.pk, 'worker': self.worker.pk,
            'id': 0, 'state': 'failed', 'error': 'DNS_RESOLUTION_FAILED',
            'since': (timezone.now()-timedelta(hours=1)).isoformat(),
            'until': (timezone.now()+timedelta(hours=1)).isoformat()})
        self.assertEqual([e.pk for e in response.context['page']], [wanted.pk])
        self.assertContains(response, 'Проверьте DNS')
        self.assertContains(response, 'ERROR')

    def test_invalid_filters_do_not_silently_show_everything(self):
        self.login()
        self.event()
        for query in ({'id': '-1'}, {'id': str(2**64)}, {'since': 'bad'},
                      {'since': '2026-09-22T12:00', 'until': '2026-09-21T12:00'}):
            response = self.client.get('/logs/', query)
            self.assertFalse(response.context['form'].is_valid())
            self.assertEqual(response.context['page'].paginator.count, 0)

    def test_pagination_and_no_arbitrary_payload_display(self):
        self.login()
        for _ in range(51):
            self.event(token='secret-do-not-render', url='https://example.invalid/?secret=abc')
        first = self.client.get('/logs/', {'state': 'failed', 'worker': self.worker.pk})
        self.assertEqual(len(first.context['rows']), 50)
        self.assertContains(first, 'page=2')
        self.assertContains(first, 'state=failed')
        self.assertNotContains(first, 'secret-do-not-render')
        self.assertNotContains(first, 'example.invalid')
        second = self.client.get('/logs/', {'state': 'failed', 'worker': self.worker.pk, 'page': 2})
        self.assertEqual(len(second.context['rows']), 1)
        self.assertContains(second, '<input type="hidden" name="state" value="failed">', html=True)
        self.assertContains(second, f'<input type="hidden" name="worker" value="{self.worker.pk}">', html=True)
        self.assertNotContains(second, '<input type="hidden" name="page"')
        self.assertContains(second, 'min="1" max="2" value="2"')

    def test_job_history_keeps_scope_and_filters(self):
        self.login()
        event = self.event()
        response = self.client.get(f'/jobs/{self.job.pk}/history/', {'id': 0, 'state': 'failed'})
        self.assertEqual([e.pk for e in response.context['page']], [event.pk])
        response = self.client.get(f'/jobs/{self.job.pk}/history/', {'job': self.job.pk + 100})
        self.assertEqual(response.context['page'].paginator.count, 0)

    def test_lifecycle_results_and_error_level(self):
        self.login()
        event = Event.objects.create(job=self.job, action='failed', details={})
        response = self.client.get('/logs/', {'state': 'failed'})
        self.assertEqual([e.pk for e in response.context['page']], [event.pk])
        self.assertEqual(response.context['rows'][0]['level'], 'ERROR')

    def test_html_is_escaped(self):
        self.login()
        self.job.name = '<script>alert(1)</script>'
        self.job.save()
        self.event()
        response = self.client.get('/logs/')
        self.assertNotContains(response, '<script>alert(1)</script>')
        self.assertContains(response, '&lt;script&gt;')

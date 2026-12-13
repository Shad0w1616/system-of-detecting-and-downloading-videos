from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.auth.hashers import check_password
from django.core.management import call_command
from django.test import TestCase, override_settings
from .models import Job, Worker


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class PanelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('setup_roles', verbosity=0)
        cls.admin = get_user_model().objects.create_user('admin', password='test')
        cls.admin.groups.add(Group.objects.get(name='administrator'))
        cls.viewer = get_user_model().objects.create_user('viewer', password='test')
        cls.viewer.groups.add(Group.objects.get(name='viewer'))

    def test_login_and_anonymous_redirect(self):
        self.assertRedirects(self.client.get('/'), '/login/?next=/')
        self.assertContains(self.client.get('/login/'), 'Вход в координатор')
        self.assertRedirects(self.client.post('/login/', {'username': 'admin', 'password': 'test'}), '/overview/')

    def test_overview_and_monitoring_use_live_coordinator_data(self):
        response = self.client.get('/api/overview')
        self.assertEqual(response.status_code, 302)
        self.client.force_login(self.viewer)
        job = Job.objects.create(name='Overview event', created_by=self.admin, status='running')
        job.events.create(action='start', details={'to': 'running'})
        summary = self.client.get('/api/overview').json()
        self.assertEqual(summary['running'], 1)
        self.assertEqual(summary['events'][0]['job_id'], job.pk)
        self.assertContains(self.client.get('/overview/'), 'Совокупный трафик фермы')
        self.assertContains(self.client.get('/monitoring/'), '15 мин')
        self.assertNotContains(self.client.get('/monitoring/'), 'data-terminal-open')
        self.assertNotContains(self.client.get('/overview/'), 'База видео')

    def test_web_workflow(self):
        self.client.force_login(self.admin)
        response = self.client.post('/workers/new/', {'name': 'worker', 'host': 'localhost', 'ssh_port': 22,
            'ssh_user': 'agent', 'storage_path': '/data', 'threads': 4, 'min_free_space_gb': 0, 'enabled': 'on'})
        self.assertRedirects(response, '/workers/')
        worker = Worker.objects.get()
        response = self.client.post('/jobs/new/', {'name': 'Demo', 'range': '[0,9]', 'chunk_size': 5, 'workers': [worker.pk]})
        job = Job.objects.get()
        self.assertRedirects(response, f'/jobs/{job.pk}/')
        self.assertContains(self.client.get('/'), 'Demo')
        self.client.post(f'/jobs/{job.pk}/start/')
        job.refresh_from_db()
        self.assertEqual(job.status, 'running')
        self.assertContains(self.client.get(f'/jobs/{job.pk}/'), 'Пауза')
        token = self.client.post(f'/workers/{worker.pk}/token/')
        worker.refresh_from_db()
        self.assertTrue(check_password(token.context['token'], worker.token_hash))
        self.assertEqual(token['Cache-Control'], 'no-store')
        self.assertNotContains(self.client.get('/workers/'), token.context['token'])

    @override_settings(LES_SSH_ENABLED=True)
    def test_worker_drawer_and_inline_terminal(self):
        worker = Worker.objects.create(name='VM1', host='192.168.56.103', storage_path='/data')
        self.client.force_login(self.admin)
        for url in ('/workers/', '/overview/'):
            response = self.client.get(url)
            self.assertContains(response, 'Координатор ЛЕС')
            self.assertContains(response, 'data-worker-open')
            self.assertContains(response, f'aria-labelledby="worker-drawer-{worker.pk}"')
            self.assertContains(response, f'?worker={worker.pk}&amp;terminal=1#monitor-terminal')
        response = self.client.get('/monitoring/')
        self.assertContains(response, f'/ws/workers/{worker.pk}/terminal/')
        self.assertContains(response, 'data-terminal-host')
        self.assertNotContains(response, '<iframe')
        self.assertNotContains(response, 'id="shell-connect"')

    @override_settings(LES_SSH_ENABLED=True)
    def test_worker_actions_match_in_card_and_drawer(self):
        worker = Worker.objects.create(name='VM1', host='192.168.56.103', storage_path='/data')
        superuser = get_user_model().objects.create_superuser('deployment-admin')
        self.client.force_login(superuser)
        with patch('API.panel_ansible.enabled', return_value=True), patch('API.panel_ansible.has_saved_access', return_value=False):
            response = self.client.get('/workers/')
        for label in ('Настроить сервер', 'Открыть терминал', 'Выдать новый токен',
                      'Установить / обновить агент', 'Перезапустить агент'):
            self.assertContains(response, f'aria-label="{label}"', count=2)
        for action in ('install_update', 'restart'):
            self.assertContains(response, f'data-worker-setup="/workers/{worker.pk}/agent/{action}/"', count=2)
        self.assertContains(response, '<details open><summary>Диагностика агента</summary>')
        self.assertNotContains(response, '<canvas')

    def test_viewer_cannot_mutate(self):
        self.client.force_login(self.viewer)
        self.assertEqual(self.client.get('/').status_code, 200)
        self.assertEqual(self.client.get('/workers/').status_code, 200)
        for url in ['/jobs/new/', '/workers/new/', '/workers/1/token/', '/jobs/1/start/']:
            self.assertEqual(self.client.post(url, {}).status_code, 403)

    def test_bare_number_creates_zero_based_range_and_page_opens(self):
        self.client.force_login(self.admin)
        worker = Worker.objects.create(name='range-test', host='localhost', ssh_user='agent',
                                       storage_path='/data', min_free_space_gb=0, free_bytes=10**9)
        for value, bounds in [('200810246', (0, 200810246)),
                              ('[200810246,200810246]', (200810246, 200810246))]:
            with self.subTest(value=value):
                response = self.client.post('/jobs/new/', {'name': 'Range regression', 'range': value,
                    'chunk_size': 1, 'workers': [worker.pk]})
                job = Job.objects.latest('pk')
                self.assertRedirects(response, f'/jobs/{job.pk}/')
                self.assertEqual((job.range_start, job.range_end), bounds)
                self.assertEqual(job.next_id, bounds[0])
        self.assertContains(self.client.get('/jobs/new/'), 'число A — от 0 до A')

    def test_validation_does_not_create_job(self):
        self.client.force_login(self.admin)
        response = self.client.post('/jobs/new/', {'name': 'Bad', 'range': '[9,0]', 'chunk_size': 0})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Job.objects.exists())

    def test_user_content_is_escaped(self):
        self.client.force_login(self.admin)
        Job.objects.create(name='<script>alert(1)</script>', created_by=self.admin)
        response = self.client.get('/')
        self.assertContains(response, '&lt;script&gt;')
        self.assertNotContains(response, '<script>alert(1)</script>')

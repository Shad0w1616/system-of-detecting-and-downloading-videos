from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase, SimpleTestCase, Client
from .models import Job, RangeChunk, Worker
from .services import MAX_ID, parse_range


class RangeTests(SimpleTestCase):
    def test_supported_ranges(self):
        for value, expected in [('', (0, None)), ('  ', (0, None)), ('0', (0, 0)),
                                ('42', (0, 42)), ('[3,3]', (3, 3)),
                                ('[ 3, 9 ]', (3, 9)), ('[3,]', (3, None))]:
            with self.subTest(value=value):
                self.assertEqual(parse_range(value), expected)

    def test_invalid_ranges(self):
        for value in ['-1', '[9,3]', '[,9]', '[1.5,2]', '1,2', None, 12, str(MAX_ID + 1), '9' * 5000]:
            with self.subTest(value=str(value)[:30]):
                with self.assertRaises(ValidationError):
                    parse_range(value)


class CoordinatorTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('admin', password='test-password')
        self.client.force_login(self.user)
        self.worker = Worker.objects.create(name='worker-1', host='localhost', ssh_user='worker', storage_path='/data')

    def create(self, **overrides):
        data = {'name': 'Test', 'range': '[10,20]', 'worker_ids': [self.worker.pk]}
        data.update(overrides)
        return self.client.post('/api/jobs', data, content_type='application/json')

    def action(self, job_id, action):
        return self.client.post(f'/api/jobs/{job_id}/{action}')

    def test_create_and_read(self):
        response = self.create()
        self.assertEqual(response.status_code, 201)
        job = Job.objects.get()
        self.assertEqual(job.next_id, 10)
        self.assertEqual(job.events.get().action, 'created')
        self.assertEqual(response.json()['total_ids'], 11)
        self.assertEqual(self.client.get(f'/api/jobs/{job.pk}').json()['status'], 'created')
        self.assertEqual(self.client.get('/api/jobs').json()['count'], 1)

    def test_open_range(self):
        self.assertIsNone(self.create(range='').json()['total_ids'])

    def test_invalid_payloads_leave_no_records(self):
        for data in [{'range': '[20,10]'}, {'chunk_size': True}, {'chunk_size': 0},
                     {'worker_ids': [999]}, {'worker_ids': [True]}, {'name': ''}, {'status': 'completed'}]:
            with self.subTest(data=data):
                self.assertEqual(self.create(**data).status_code, 400)
        self.assertFalse(Job.objects.exists())

    def test_bad_json(self):
        for body in ['{', '[]', 'null']:
            self.assertEqual(self.client.post('/api/jobs', body, content_type='application/json').status_code, 400)

    def test_lifecycle_and_audit(self):
        pk = self.create().json()['id']
        for action, status in [('start', 'running'), ('pause', 'paused'), ('resume', 'running'), ('stop', 'stopped')]:
            self.assertEqual(self.action(pk, action).json()['status'], status)
        self.assertEqual(self.action(pk, 'start').status_code, 409)
        self.assertEqual(Job.objects.get(pk=pk).events.count(), 5)

    def test_requires_worker(self):
        pk = self.create(worker_ids=[]).json()['id']
        self.assertEqual(self.action(pk, 'start').status_code, 409)

    def test_active_chunk_keeps_pause_pending(self):
        pk = self.create().json()['id']
        self.action(pk, 'start')
        RangeChunk.objects.create(job_id=pk, range_start=10, range_end=20, status='leased', leased_by=self.worker)
        self.assertEqual(self.action(pk, 'pause').json()['status'], 'pausing')
        self.assertEqual(self.action(pk, 'stop').json()['status'], 'stopping')

    def test_permissions(self):
        self.client.logout()
        self.assertEqual(self.client.get('/api/jobs').status_code, 401)
        viewer = get_user_model().objects.create_user('viewer')
        viewer.user_permissions.add(Permission.objects.get(codename='view_job', content_type__app_label='API'))
        self.client.force_login(viewer)
        self.assertEqual(self.client.get('/api/jobs').status_code, 200)
        self.assertEqual(self.create().status_code, 403)

    def test_csrf_enforced(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post('/api/jobs', {}, content_type='application/json').status_code, 403)

    def test_missing_and_wrong_method(self):
        self.assertEqual(self.client.get('/api/jobs/999').status_code, 404)
        self.assertEqual(self.client.get('/api/jobs/999/start').status_code, 405)

    def test_database_range_constraint(self):
        pk = self.create().json()['id']
        with self.assertRaises(IntegrityError), transaction.atomic():
            Job.objects.filter(pk=pk).update(range_end=0)

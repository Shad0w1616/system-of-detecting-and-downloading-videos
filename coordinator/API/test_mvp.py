from datetime import timedelta
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from .models import Job, RangeChunk, Worker


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class MVPSmokeTests(TestCase):
    def test_three_agents_with_failure_finish_via_http(self):
        user = get_user_model().objects.create_superuser('smoke', password='test')
        self.client.force_login(user)
        workers = [Worker.objects.create(name=f'smoke-{i}', host='localhost', ssh_user='agent', storage_path='/data',
                   min_free_space_gb=0, token_hash=make_password(f'token-{i}')) for i in range(3)]
        job = self.client.post('/api/jobs', {'name': 'Smoke', 'range': '[0,8]', 'chunk_size': 3,
             'worker_ids': [w.pk for w in workers]}, content_type='application/json').json()
        self.assertEqual(self.client.post(f"/jobs/{job['id']}/start/").status_code, 302)

        def post(index, endpoint, data):
            response = self.client.post(f'/api/workers/{workers[index].pk}/{endpoint}', data,
                content_type='application/json', HTTP_AUTHORIZATION=f'Bearer token-{index}')
            self.assertEqual(response.status_code, 200, response.content)
            return response.json()

        chunks = []
        for i in range(3):
            post(i, 'register', {'storage_path': '/data',
                                 'agent_info': {'version': '0.7.0', 'protocol': 3, 'metrics': {}}})
            post(i, 'heartbeat', {'free_bytes': 1000})
            chunks.append(post(i, 'lease', {})['chunk'])
        dead = chunks[0]
        post(0, 'heartbeat', {'chunk_id': dead['id'], 'attempt': dead['attempt'],
                             'results': [{'external_id': 0, 'status': 'not_found'}]})
        RangeChunk.objects.filter(pk=dead['id']).update(lease_expires_at=timezone.now() - timedelta(seconds=1))
        call_command('recover_leases')
        for i in (1, 2):
            chunk = chunks[i]
            post(i, 'heartbeat', {'chunk_id': chunk['id'], 'attempt': chunk['attempt'],
                'results': [{'external_id': n, 'status': 'not_found'} for n in range(chunk['range_start'], chunk['range_end'] + 1)]})
        reassigned = post(1, 'lease', {})['chunk']
        self.assertEqual(reassigned['id'], dead['id'])
        self.assertEqual(reassigned['confirmed_ids'], [0])
        post(1, 'heartbeat', {'chunk_id': reassigned['id'], 'attempt': reassigned['attempt'],
             'results': [{'external_id': n, 'status': 'not_found'} for n in (1, 2)]})
        result = self.client.get(f"/api/jobs/{job['id']}").json()
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['processed_ids'], 9)
        self.assertContains(self.client.get(f"/jobs/{job['id']}/"), 'completed')
        self.assertEqual(Job.objects.get(pk=job['id']).items.count(), 9)

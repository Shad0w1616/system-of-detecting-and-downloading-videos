"""Linux acceptance: actual agent subprocess, HTTP API, local HLS and FFmpeg."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.test import LiveServerTestCase, override_settings
from .models import Item, Worker
from .services import create_job, transition_job


@unittest.skipUnless(sys.platform == 'linux' and shutil.which('ffmpeg'), 'Linux and FFmpeg required')
@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class EndToEndTests(LiveServerTestCase):
    def setUp(self):
        # TransactionTestCase flush removes rows seeded by migrations between tests.
        from .models import RequestBudget
        RequestBudget.objects.get_or_create(name='global')

    def test_three_agent_processes_handle_100_ids(self):
        self.run_parallel_fixture(3, 100, 34)

    def test_twenty_agent_processes_handle_200_simultaneous_requests(self):
        self.run_parallel_fixture(20, 200, 10)

    def run_parallel_fixture(self, worker_count, total, parallel):
        from testing.mock_source import running_source
        with tempfile.TemporaryDirectory() as temp:
            user = get_user_model().objects.create_user('three-agents')
            workers = []
            for index in range(worker_count):
                storage = Path(temp) / str(index)
                storage.mkdir()
                workers.append(Worker.objects.create(name=f'local-{index}', host='localhost', ssh_user='test',
                    storage_path=str(storage), min_free_space_gb=0, threads=parallel,
                    token_hash=make_password('local-test-only')))
            job = create_job({'name': 'Parallel local IDs', 'range': f'[100,{99 + total}]', 'chunk_size': parallel,
                              'worker_ids': [w.pk for w in workers],
                              'options': {
                                  'page_rate_rps': 1000,
                                  'global_rate_rps': 1000,
                                  'max_connections': parallel,
                                  'request_timeout_seconds': 180,
                              }}, user)
            transition_job(job.pk, 'start', user)
            processes = []
            logs = []
            try:
                with running_source(Path(temp), simultaneous=total, barrier_timeout=120) as server:
                    for worker in workers:
                        log = tempfile.TemporaryFile()
                        logs.append(log)
                        processes.append(subprocess.Popen([sys.executable, '-m', 'agent',
                            '--coordinator', self.live_server_url, '--worker-id', str(worker.pk),
                            '--storage', worker.storage_path, '--max-parallel', str(parallel), '--once',
                            '--test-source', f'http://127.0.0.1:{server.server_port}'],
                            cwd=Path(__file__).resolve().parents[2],
                            env={**os.environ, 'LES_AGENT_TOKEN': 'local-test-only'},
                            stdout=log, stderr=log))
                        # Register sequentially against SQLite; the source barrier
                        # still holds all media requests until the full load arrives.
                        if worker_count > 3:
                            deadline = time.monotonic() + 20
                            while time.monotonic() < deadline:
                                log.seek(0)
                                if b'Processing chunk' in log.read():
                                    break
                                if processes[-1].poll() is not None:
                                    self.fail('Agent exited during registration')
                                time.sleep(0.1)
                            else:
                                self.fail('Agent did not acquire its initial chunk')
                    for process in processes:
                        try:
                            self.assertEqual(process.wait(timeout=60), 0)
                        except subprocess.TimeoutExpired:
                            details = []
                            for log in logs:
                                log.seek(0)
                                details.append(log.read().decode(errors='replace')[-4000:])
                            self.fail('\n'.join(details))
                job.refresh_from_db()
                self.assertEqual(job.status, 'completed')
                self.assertEqual(job.items.count(), total)
                self.assertEqual(job.items.values('external_id').distinct().count(), total)
                self.assertEqual(job.items.values('worker_id').distinct().count(), worker_count)
                self.assertEqual(server.peak_requests, total)
                self.assertEqual(job.events.filter(action='agent_attempt', details__state='started').count(), total)
                self.assertEqual(job.events.filter(action='agent_attempt', details__state='not_found').count(), total)
                print(f'LOAD workers={worker_count} unique_ids={total} peak_http={server.peak_requests}', flush=True)
            finally:
                for process in processes:
                    if process.poll() is None:
                        process.kill()
                    process.wait()
                for log in logs:
                    log.close()

    def test_real_agent_reports_verified_file(self):
        from testing.mock_source import generate_media, running_source
        with tempfile.TemporaryDirectory() as temp:
            storage = Path(temp) / 'storage'
            storage.mkdir()
            source = Path(temp) / 'media'
            generate_media(source)
            user = get_user_model().objects.create_user('acceptance')
            worker = Worker.objects.create(name='acceptance', host='localhost', ssh_user='test',
                storage_path=str(storage), min_free_space_gb=0, threads=1, token_hash=make_password('local-test-only'))
            job = create_job({'name': 'Local HLS', 'range': '[1,1]', 'chunk_size': 1,
                              'worker_ids': [worker.pk]}, user)
            transition_job(job.pk, 'start', user)
            with running_source(source) as server:
                run = subprocess.run([sys.executable, '-m', 'agent', '--coordinator', self.live_server_url,
                    '--worker-id', str(worker.pk), '--storage', str(storage), '--once',
                    '--test-source', f'http://127.0.0.1:{server.server_port}'],
                    cwd=Path(__file__).resolve().parents[2],
                    env={**os.environ, 'LES_AGENT_TOKEN': 'local-test-only'},
                    capture_output=True, text=True, timeout=45)
            self.assertEqual(run.returncode, 0, run.stderr)
            job.refresh_from_db()
            self.assertEqual(job.status, 'completed', run.stderr)
            item = Item.objects.get(job=job)
            self.assertEqual(item.status, 'completed')
            self.assertTrue(Path(item.file_info['local_path']).is_file())
            self.assertGreater(item.file_info['size'], 0)
            self.assertEqual(job.events.filter(action='agent_attempt', details__state='found').count(), 1)
            self.assertEqual(job.events.filter(action='agent_attempt', details__state='completed').count(), 1)

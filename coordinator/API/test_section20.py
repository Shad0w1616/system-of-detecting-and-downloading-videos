"""Progress boundaries and bulk allocation/result integration checks."""
from datetime import timedelta
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from .models import Item, Job, RangeChunk, Worker
from .presentation import dashboard_snapshot
from .services import create_job, transition_job
from .agent_services import lease, report


class Section20Tests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('section20')

    def test_progress_eta_empty_partial_complete_and_open_range(self):
        now = timezone.now()
        job = Job.objects.create(created_by=self.user, range_start=0, range_end=99,
                                 status='running', started_at=now-timedelta(seconds=100))
        chunk = RangeChunk.objects.create(job=job, range_start=0, range_end=99)
        with patch('API.presentation.timezone.now', return_value=now):
            empty = dashboard_snapshot()['jobs'][0]
            self.assertEqual(empty['progress_percent'], 0)
            self.assertIsNone(empty['eta_seconds'])
            Item.objects.bulk_create([Item(job=job, chunk=chunk, external_id=i, status='not_found') for i in range(25)])
            row = dashboard_snapshot()['jobs'][0]
            self.assertEqual(row['progress_percent'], 25)
            self.assertEqual(row['eta_seconds'], 300)
            job.status = 'completed'
            job.save()
            self.assertIsNone(dashboard_snapshot()['jobs'][0]['eta_seconds'])
            job.status, job.range_end = 'running', None
            job.save()
            row = dashboard_snapshot()['jobs'][0]
            self.assertIsNone(row['progress_percent'])
            self.assertIsNone(row['eta_seconds'])

    def test_ten_thousand_missing_ids_dynamic_blocks_and_replayed_results(self):
        workers = [Worker.objects.create(name=f'bulk-{i}', host='localhost', ssh_user='test',
                    storage_path='/tmp/test', min_free_space_gb=0, free_bytes=10**9, threads=100) for i in range(20)]
        job = create_job({'name': '10000 missing', 'range': '[0,9999]', 'chunk_size': 1000,
                          'worker_ids': [w.pk for w in workers]}, self.user)
        transition_job(job.pk, 'start', self.user)
        for _ in range(1000):
            for worker in workers:
                chunk = lease(worker.pk)
                if chunk is None:
                    continue
                payload = {'chunk_id': chunk.pk, 'attempt': chunk.attempt,
                           'results': [{'external_id': i, 'status': 'not_found'}
                                       for i in range(chunk.range_start, chunk.range_end+1)]}
                report(worker.pk, payload)
                report(worker.pk, payload)
            job.refresh_from_db()
            if job.status == 'completed':
                break
        self.assertEqual(job.status, 'completed')
        self.assertEqual(job.items.count(), 10000)
        self.assertEqual(job.items.values('external_id').distinct().count(), 10000)
        bounds = list(job.chunks.order_by('range_start').values_list('range_start', 'range_end'))
        self.assertEqual(bounds[0][0], 0)
        self.assertEqual(bounds[-1][1], 9999)
        self.assertTrue(all(a[1]+1 == b[0] for a,b in zip(bounds,bounds[1:])))
        print(f'LOAD unique_ids=10000 blocks={len(bounds)} workers={job.items.values("worker_id").distinct().count()}', flush=True)

import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import uuid
import shutil
from concurrent.futures import ThreadPoolExecutor
from django.conf import settings
from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, connections
from django.test import TransactionTestCase, SimpleTestCase, override_settings
from unittest.mock import patch
from coordinator.database import configuration
from .models import Job, Worker


class DatabaseConfigurationTests(SimpleTestCase):
    def test_file_shared_by_all_processes_and_explicit_sqlite_override(self):
        import json
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory) / 'coordinator'
            config = Path(directory) / 'database.json'
            config.write_text(json.dumps({'LES_DB_BACKEND': 'postgresql', 'POSTGRES_DB': 'les',
                                         'POSTGRES_USER': 'les', 'POSTGRES_PASSWORD': 'test'}))
            with patch.dict(os.environ, {'LES_DB_CONFIG': str(config)}, clear=True):
                self.assertEqual(configuration(base)[0]['default']['ENGINE'], 'django.db.backends.postgresql')
                os.environ['LES_DB_BACKEND'] = 'sqlite'
                self.assertEqual(configuration(base)[0]['default']['ENGINE'], 'django.db.backends.sqlite3')


@unittest.skipUnless(connection.vendor == 'postgresql', 'Requires PostgreSQL')
class PostgreSQLImportTests(TransactionTestCase):
    def test_three_connections_lease_distinct_blocks(self):
        from .agent_services import lease
        user = User.objects.create(username='lease-owner')
        job = Job.objects.create(created_by=user, range_start=1, next_id=1, range_end=1000,
                                 chunk_size=10, status='running')
        workers = [Worker.objects.create(name=f'vm-{i}', host='localhost', ssh_user='test',
                                         storage_path='/srv/videos', min_free_space_gb=0,
                                         free_bytes=10**10) for i in range(3)]
        job.workers.add(*workers)
        def acquire(worker):
            try:
                chunk = lease(worker.pk)
                return chunk.pk, chunk.range_start, chunk.range_end
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=3) as pool:
            chunks = list(pool.map(acquire, workers))
        self.assertEqual(len({chunk[0] for chunk in chunks}), 3)
        ranges = sorted((start, end) for _, start, end in chunks)
        self.assertTrue(all(left[1] < right[0] for left, right in zip(ranges, ranges[1:])))

    def test_postgres_backup_restores_to_separate_database(self):
        import psycopg
        from psycopg import sql
        if not (settings.LES_PG_BIN or shutil.which('pg_dump')):
            self.skipTest('Set LES_PG_BIN for PostgreSQL client tools')
        db = settings.DATABASES['default']
        params = dict(dbname=db['NAME'], user=db['USER'], password=db.get('PASSWORD', ''),
                      host=db['HOST'], port=db['PORT'], autocommit=True)
        destination = 'les_restore_test_' + uuid.uuid4().hex
        User.objects.create(username='backup-user')
        with psycopg.connect(**params) as admin:
            admin.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(destination)))
            try:
                with tempfile.TemporaryDirectory() as directory, override_settings(BASE_DIR=Path(directory) / 'coordinator'):
                    output = io.StringIO()
                    call_command('backup_state', stdout=output)
                    archive = output.getvalue().strip()
                    call_command('restore_state', archive, destination_database=destination, stdout=io.StringIO())
                    with psycopg.connect(**{**params, 'dbname': destination}) as restored:
                        self.assertEqual(restored.execute("SELECT username FROM auth_user WHERE username='backup-user'").fetchone(), ('backup-user',))
                    with self.assertRaisesMessage(CommandError, 'must be empty'):
                        call_command('restore_state', archive, destination_database=destination, stdout=io.StringIO())
            finally:
                admin.execute(sql.SQL('DROP DATABASE {}').format(sql.Identifier(destination)))

    def test_import_preserves_ids_secrets_links_and_resets_sequences(self):
        original_databases = type(self).databases
        type(self).databases = original_databases | {'sqlite_import_source'}
        self.addCleanup(setattr, type(self), 'databases', original_databases)
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'source.sqlite3'
            env = os.environ.copy()
            env.update(LES_DB_BACKEND='sqlite', LES_SQLITE_PATH=str(source),
                       LES_DB_CONFIG=str(Path(directory) / 'absent.json'), PYTHONIOENCODING='utf-8')
            manage = [sys.executable, str(settings.BASE_DIR / 'manage.py')]
            subprocess.run(manage + ['migrate', '--noinput'], env=env, check=True, capture_output=True)
            script = """
from django.contrib.auth.models import User, Group
from API.models import Job, Worker
u = User.objects.create(id=42, username='migration-user', password='preserve-password-hash')
g = Group.objects.create(name='viewer')
u.groups.add(g)
w = Worker.objects.create(id=55, name='Тест ВМ', host='127.0.0.1', ssh_user='test', storage_path='/srv/videos', token_hash='preserve-token-hash')
j = Job.objects.create(id=66, name='Задание', created_by=u, options={'threads': 3, 'nested': {'value': 1}}, range_start=10, range_end=20)
j.workers.add(w)
"""
            subprocess.run(manage + ['shell', '-c', script], env=env, check=True, capture_output=True)
            call_command('import_sqlite', str(source), confirm_offline=True, stdout=io.StringIO())
            call_command('import_sqlite', str(source), confirm_offline=True, verify_only=True, stdout=io.StringIO())
            self.assertEqual(User.objects.get(pk=42).password, 'preserve-password-hash')
            self.assertEqual(Worker.objects.get(pk=55).token_hash, 'preserve-token-hash')
            self.assertEqual(Job.objects.get(pk=66).workers.get().pk, 55)
            self.assertEqual(User.objects.get(pk=42).groups.get().name, 'viewer')
            self.assertGreater(User.objects.create(username='after-import').pk, 42)
            with self.assertRaisesMessage(CommandError, 'Verification failed'):
                call_command('import_sqlite', str(source), confirm_offline=True, verify_only=True, stdout=io.StringIO())
            with self.assertRaisesMessage(CommandError, 'contains application data'):
                call_command('import_sqlite', str(source), confirm_offline=True, stdout=io.StringIO())
            self.assertTrue(User.objects.filter(username='after-import').exists())

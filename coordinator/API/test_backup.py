from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from io import StringIO
from unittest.mock import patch
import sqlite3
from django.test import SimpleTestCase
from .management.commands.backup_state import Command


class BackupTests(SimpleTestCase):
    def test_snapshot_restores_data_and_prunes_only_owned_files(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / 'source.sqlite3'
            with sqlite3.connect(source) as db:
                db.execute('CREATE TABLE sample(value TEXT)')
                db.execute("INSERT INTO sample VALUES ('preserved')")
            db.close()
            fake = SimpleNamespace(BASE_DIR=root / 'coordinator', DATABASES={'default': {
                'ENGINE': 'django.db.backends.sqlite3', 'NAME': source}})
            directory = root / '.local' / 'backups'
            directory.mkdir(parents=True)
            unrelated = directory / 'manual.sqlite3'
            unrelated.write_bytes(b'keep')
            with patch('API.management.commands.backup_state.settings', fake):
                for _ in range(3):
                    command = Command(stdout=StringIO())
                    command.handle(keep=2)
            files = list(directory.glob('coordinator-*.sqlite3'))
            self.assertEqual(len(files), 2)
            self.assertTrue(unrelated.exists())
            with sqlite3.connect(files[-1]) as backup, sqlite3.connect(root / 'restored.sqlite3') as restored:
                backup.backup(restored)
                self.assertEqual(restored.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
                self.assertEqual(restored.execute('SELECT value FROM sample').fetchone()[0], 'preserved')
            backup.close()
            restored.close()

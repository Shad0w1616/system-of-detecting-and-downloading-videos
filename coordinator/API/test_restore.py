from contextlib import closing
from io import StringIO
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from django.core.management.base import CommandError
from django.test import SimpleTestCase
from .management.commands.restore_state import Command, TABLES


class RestoreTests(SimpleTestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'snapshot.sqlite3'
        with closing(sqlite3.connect(self.source)) as connection:
            for table in TABLES:
                connection.execute(f'CREATE TABLE "{table}" (value TEXT)')
                connection.execute(f'INSERT INTO "{table}" VALUES (?)', ('preserved',))
            connection.commit()
        self.settings = patch('API.management.commands.restore_state.settings',
            SimpleNamespace(DATABASES={'default': {'NAME': self.root / 'live.sqlite3'}}))
        self.settings.start()
        self.addCleanup(self.settings.stop)

    def run_restore(self, destination=None):
        Command(stdout=StringIO()).handle(snapshot=str(self.source), destination=destination)

    def test_restore_preserves_all_tables_and_source(self):
        before = self.source.read_bytes()
        destination = self.root / 'restored.sqlite3'
        self.run_restore(str(destination))
        with closing(sqlite3.connect(destination)) as connection:
            for table in TABLES:
                self.assertEqual(connection.execute(f'SELECT value FROM "{table}"').fetchone(), ('preserved',))
        self.assertEqual(self.source.read_bytes(), before)
        self.run_restore()  # check-only

    def test_refuses_existing_file_and_live_destination(self):
        for destination in (self.source, self.root / 'live.sqlite3'):
            with self.assertRaises(CommandError):
                self.run_restore(str(destination))
        self.assertFalse((self.root / 'live.sqlite3').exists())

    def test_corruption_does_not_leave_output(self):
        self.source.write_bytes(b'not sqlite')
        target = self.root / 'restored.sqlite3'
        with self.assertRaises(CommandError):
            self.run_restore(str(target))
        self.assertFalse(target.exists())

    def test_wrong_database_rejected(self):
        with closing(sqlite3.connect(self.source)) as connection:
            connection.execute('DROP TABLE API_job')
        with self.assertRaises(CommandError):
            self.run_restore()

    def test_foreign_key_damage_rejected(self):
        with closing(sqlite3.connect(self.source)) as connection:
            connection.execute('CREATE TABLE parent(id INTEGER PRIMARY KEY)')
            connection.execute('CREATE TABLE child(id INTEGER REFERENCES parent(id))')
            connection.execute('INSERT INTO child VALUES (1)')
            connection.commit()
        with self.assertRaises(CommandError):
            self.run_restore()

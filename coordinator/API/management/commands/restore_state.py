"""Validate and restore a SQLite snapshot to a NEW file, never over live state."""
from contextlib import closing
from pathlib import Path
import os
import sqlite3
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


TABLES = ('django_migrations', 'auth_user', 'API_job', 'API_worker', 'API_rangechunk', 'API_item', 'API_event')


def inspect_snapshot(connection):
    if connection.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
        raise CommandError('Integrity check failed; this snapshot cannot be restored.')
    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not set(TABLES).issubset(tables):
        raise CommandError('Not a coordinator database: required tables are missing.')
    if connection.execute('PRAGMA foreign_key_check').fetchone():
        raise CommandError('Foreign key check failed.')
    return {table: connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0] for table in TABLES}


class Command(BaseCommand):
    help = 'Validate a backup, optionally restore it to a new file without replacing the live database.'

    def add_arguments(self, parser):
        parser.add_argument('snapshot')
        parser.add_argument('--destination', help='New output file; existing files are never overwritten.')
        parser.add_argument('--destination-database', help='Existing empty PostgreSQL database, never the active database.')

    def handle(self, **options):
        source = Path(options['snapshot']).resolve()
        if not source.is_file():
            raise CommandError('Snapshot does not exist.')
        if source.suffix == '.dump':
            return self.restore_postgres(source, options)
        if options.get('destination_database'):
            raise CommandError('Use import_sqlite to migrate SQLite data to PostgreSQL; this option requires a .dump archive.')
        target = Path(options['destination']).absolute() if options.get('destination') else None
        if target and (target.exists() or target.is_symlink() or target.resolve() == Path(settings.DATABASES['default']['NAME']).resolve()):
            raise CommandError('Destination must be a new file, not the active database.')
        owned = False
        try:
            with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as reader:
                counts = inspect_snapshot(reader)
                if target:
                    # Exclusive creation prevents accidental replacement, including a race.
                    descriptor = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                    os.close(descriptor)
                    owned = True
                    with closing(sqlite3.connect(target)) as writer:
                        reader.backup(writer)
                        if inspect_snapshot(writer) != counts:
                            raise CommandError('Restored row counts differ from snapshot.')
            self.stdout.write('Verified coordinator snapshot: ' + ', '.join(f'{key}={value}' for key, value in counts.items()))
            if target:
                self.stdout.write(f'Restored to {target}. The running coordinator was not modified.')
        except (sqlite3.Error, OSError, CommandError) as exc:
            if owned:
                target.unlink(missing_ok=True)
            if isinstance(exc, CommandError):
                raise
            raise CommandError('Restore failed; check snapshot, destination permissions and disk space.') from exc

    def restore_postgres(self, source, options):
        import psycopg
        from API.postgres_tools import run_tool
        db = settings.DATABASES['default']
        if db['ENGINE'] != 'django.db.backends.postgresql' or options.get('destination'):
            raise CommandError('Use PostgreSQL configuration and --destination-database for a .dump archive.')
        run_tool('pg_restore', ['--list', str(source)])
        target = options.get('destination_database')
        if not target:
            self.stdout.write('Archive directory readable. To verify restoration use --destination-database with an empty database.')
            return
        if target == db['NAME']:
            raise CommandError('Refusing to restore over the active database.')
        with psycopg.connect(dbname=target, user=db['USER'], password=db['PASSWORD'],
                             host=db['HOST'], port=db['PORT'], connect_timeout=10,
                             sslmode=db.get('OPTIONS', {}).get('sslmode', 'prefer')) as connection:
            count = connection.execute("SELECT count(*) FROM pg_tables WHERE schemaname NOT IN ('pg_catalog', 'information_schema')").fetchone()[0]
            if count:
                raise CommandError('Destination database must be empty.')
        run_tool('pg_restore', ['--exit-on-error', '--single-transaction', '--no-owner', '--no-acl',
                                '--dbname', target, str(source)], database=target)
        self.stdout.write('Restored into the separate database. Active database was not changed.')

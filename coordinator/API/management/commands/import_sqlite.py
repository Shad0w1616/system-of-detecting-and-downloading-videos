"""Import an offline SQLite snapshot into an otherwise empty PostgreSQL database."""
import hashlib
import json
from datetime import datetime, time
from pathlib import Path
from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.core.management.color import no_style
from django.db import connections, transaction
from django.db.migrations.recorder import MigrationRecorder
from django.core.serializers.json import DjangoJSONEncoder


class ExactEncoder(DjangoJSONEncoder):
    def default(self, value):
        if isinstance(value, (datetime, time)):
            return value.isoformat()  # Preserve microseconds when verifying timestamps.
        return super().default(value)


def fingerprint(model, alias):
    digest = hashlib.sha256()
    count = 0
    fields = [f.attname for f in model._meta.local_fields]
    for row in model._base_manager.using(alias).order_by(model._meta.pk.attname).values_list(*fields).iterator(chunk_size=1000):
        digest.update(json.dumps(row, cls=ExactEncoder, sort_keys=True, ensure_ascii=False).encode('utf-8'))
        digest.update(b'\n')
        count += 1
    return count, digest.hexdigest()


class Command(BaseCommand):
    help = 'Copy an offline SQLite backup to empty PostgreSQL, preserving IDs, secrets, timestamps and M2M links.'

    def add_arguments(self, parser):
        parser.add_argument('snapshot')
        parser.add_argument('--confirm-offline', action='store_true')
        parser.add_argument('--verify-only', action='store_true', help='Compare every row without modifying PostgreSQL.')

    def handle(self, **options):
        target = connections['default']
        if target.vendor != 'postgresql':
            raise CommandError('Target must be PostgreSQL.')
        if not options['confirm_offline']:
            raise CommandError('Stop coordinator writers, back up SQLite, then use --confirm-offline.')
        path = Path(options['snapshot']).resolve()
        if not path.is_file():
            raise CommandError('Snapshot does not exist.')
        alias = 'sqlite_import_source'
        source_config = connections.configure_settings({'default': {
            'ENGINE': 'django.db.backends.sqlite3', 'NAME': path.as_uri() + '?mode=ro',
            'OPTIONS': {'uri': True}}})['default']
        connections.databases[alias] = source_config
        source = connections[alias]
        models = [m for m in apps.get_models(include_auto_created=True)
                  if m._meta.managed and not m._meta.proxy]
        try:
            with source.cursor() as cursor:
                cursor.execute('PRAGMA integrity_check')
                if cursor.fetchall() != [('ok',)]:
                    raise CommandError('SQLite integrity check failed.')
                cursor.execute('PRAGMA foreign_key_check')
                if cursor.fetchone():
                    raise CommandError('SQLite contains invalid foreign keys.')
            if set(MigrationRecorder(source).applied_migrations()) != set(MigrationRecorder(target).applied_migrations()):
                raise CommandError('Source and destination migrations differ. Migrate both before importing.')
            if options['verify_only']:
                for model in models:
                    if fingerprint(model, alias) != fingerprint(model, 'default'):
                        raise CommandError(f'Verification failed for {model._meta.label}. No data changed.')
                self.stdout.write('All rows match the SQLite snapshot. No data changed.')
                return
            with transaction.atomic():
                with target.cursor() as cursor:
                    tables = ', '.join(target.ops.quote_name(m._meta.db_table) for m in models)
                    cursor.execute('LOCK TABLE ' + tables + ' IN ACCESS EXCLUSIVE MODE')
                    # migrate seeds these tables; every other table must be empty.
                    seeded = {'contenttypes.contenttype', 'auth.permission', 'api.requestbudget'}
                    for model in models:
                        if model._meta.label_lower.lower() not in seeded and model._base_manager.exists():
                            raise CommandError(f'Destination contains application data in {model._meta.label}; refusing to overwrite it.')
                    cursor.execute('TRUNCATE TABLE ' + tables)
                    cursor.execute('SET CONSTRAINTS ALL DEFERRED')
                    for model in models:
                        fields = model._meta.local_fields
                        names = ', '.join(target.ops.quote_name(f.column) for f in fields)
                        sql = 'INSERT INTO {} ({}) VALUES ({})'.format(
                            target.ops.quote_name(model._meta.db_table), names, ', '.join(['%s'] * len(fields)))
                        rows = model._base_manager.using(alias).values_list(*(f.attname for f in fields)).iterator(chunk_size=1000)
                        batch = []
                        for row in rows:
                            batch.append([f.get_db_prep_save(v, target) for f, v in zip(fields, row)])
                            if len(batch) == 1000:
                                cursor.executemany(sql, batch)
                                batch.clear()
                        if batch:
                            cursor.executemany(sql, batch)
                        expected = fingerprint(model, alias)
                        if fingerprint(model, 'default') != expected:
                            raise CommandError(f'Verification failed for {model._meta.label}. Import rolled back.')
                        self.stdout.write(f'{model._meta.label}: {expected[0]} rows verified')
                    cursor.execute('SET CONSTRAINTS ALL IMMEDIATE')
                    for sql in target.ops.sequence_reset_sql(no_style(), models):
                        cursor.execute(sql)
            self.stdout.write(self.style.SUCCESS('Import committed; all rows and relationships verified. SQLite was not changed.'))
        finally:
            source.close()
            del connections[alias]
            connections.databases.pop(alias, None)

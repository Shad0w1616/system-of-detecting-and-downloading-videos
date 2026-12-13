from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from contextlib import closing
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = 'Consistent SQLite or PostgreSQL backup (contains private application state).'

    def add_arguments(self, parser):
        parser.add_argument('--keep', type=int, default=0, help='Keep this many snapshots; zero disables pruning.')

    def handle(self, **options):
        keep = options['keep']
        if keep < 0:
            raise CommandError('keep must be non-negative')
        db = settings.DATABASES['default']
        if db['ENGINE'] == 'django.db.backends.postgresql':
            return self.postgres_backup(keep)
        if db['ENGINE'] != 'django.db.backends.sqlite3':
            raise CommandError('Unsupported database backend.')
        source = Path(db['NAME']).resolve()
        if not source.is_file():
            raise CommandError('Database not found; create a new installation with migrate.')
        directory = settings.BASE_DIR.parent / '.local' / 'backups'
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        output = directory / ('coordinator-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f') + '.sqlite3')
        import os
        descriptor = os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(descriptor)
        try:
            with closing(sqlite3.connect(f'{source.as_uri()}?mode=ro', uri=True)) as reader, closing(sqlite3.connect(output)) as writer:
                reader.backup(writer)
                if writer.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                    raise CommandError('Backup integrity check failed.')
            output.chmod(0o600)
        except (sqlite3.Error, OSError, CommandError) as exc:
            output.unlink(missing_ok=True)
            raise CommandError('SQLite backup failed.') from exc
        self.stdout.write(str(output))
        if keep:
            # Only our regular snapshot files in the fixed backup directory.
            import re
            snapshots = sorted((p for p in directory.iterdir() if not p.is_symlink() and p.is_file()
                                and re.fullmatch(r'coordinator-\d{8}T\d{12}\.sqlite3', p.name)), reverse=True)
            for old in snapshots[keep:]:
                old.unlink()

    def postgres_backup(self, keep):
        import os
        import re
        from API.postgres_tools import run_tool
        directory = settings.BASE_DIR.parent / '.local' / 'backups'
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        output = directory / ('coordinator-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f') + '.dump')
        temporary = output.with_suffix('.dump.part')
        os.close(os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        try:
            run_tool('pg_dump', ['--format=custom', '--no-owner', '--no-acl', '--file', str(temporary)])
            run_tool('pg_restore', ['--list', str(temporary)])
            os.replace(temporary, output)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise
        self.stdout.write(str(output))
        if keep:
            snapshots = sorted((p for p in directory.iterdir() if p.is_file() and not p.is_symlink()
                                and re.fullmatch(r'coordinator-\d{8}T\d{12}\.dump', p.name)), reverse=True)
            for old in snapshots[keep:]:
                old.unlink()

"""PostgreSQL client tools; credentials never appear in command arguments/logs."""
import os
from pathlib import Path
import subprocess
from django.conf import settings
from django.core.management.base import CommandError


def run_tool(tool, arguments, database=None):
    db = settings.DATABASES['default']
    env = os.environ.copy()
    env.update(PGHOST=str(db.get('HOST') or '127.0.0.1'), PGPORT=str(db.get('PORT') or '5432'),
               PGUSER=db.get('USER', ''), PGPASSWORD=db.get('PASSWORD', ''),
               PGDATABASE=database or db['NAME'], PGCONNECT_TIMEOUT='10',
               PGSSLMODE=db.get('OPTIONS', {}).get('sslmode', 'prefer'))
    binary = str(Path(settings.LES_PG_BIN) / tool) if settings.LES_PG_BIN else tool
    try:
        result = subprocess.run([binary, '--no-password', *arguments], env=env,
                                capture_output=True, timeout=1800)
    except (OSError, subprocess.TimeoutExpired):
        raise CommandError(f'{tool} could not run; check LES_PG_BIN and PostgreSQL availability.') from None
    if result.returncode:
        raise CommandError(f'{tool} failed (exit {result.returncode}); check database access and archive compatibility.')
    return result.stdout

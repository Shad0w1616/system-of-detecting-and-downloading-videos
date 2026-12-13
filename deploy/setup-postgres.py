"""Interactive local PostgreSQL setup and verified SQLite cutover. No secret CLI arguments."""
import argparse
from datetime import datetime, timezone
import getpass
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys

import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parent.parent
CANDIDATE = ROOT / '.local/database.postgres.json'
ACTIVE = ROOT / '.local/database.json'
RECEIPT = ROOT / '.local/postgres-import.json'
STAGE = 'starting'


def safe_error(exc):
    """Classify errors without echoing SQL, connection strings or secret values."""
    code = getattr(exc, 'sqlstate', None)
    text = str(exc).lower()
    if isinstance(exc, psycopg.Error):
        if code == '28P01' or 'password authentication failed' in text or 'no password supplied' in text:
            reason = 'PostgreSQL rejected authentication. Enter the PostgreSQL administrator password, not the Windows, sudo or Vault password.'
        elif code == '28000' or 'pg_hba.conf' in text:
            reason = 'PostgreSQL access rules rejected the connection. Check pg_hba.conf for this host and role.'
        elif code == '42501':
            reason = 'The PostgreSQL role lacks permission to create roles or databases. Use the PostgreSQL administrator.'
        elif 'refused' in text:
            reason = 'Connection refused. Check that PostgreSQL is running on the selected host and port.'
        elif isinstance(exc, psycopg.errors.ConnectionTimeout) or 'timeout' in text or 'timed out' in text:
            reason = 'Connection timed out. Check the host, port and PostgreSQL availability.'
        else:
            reason = 'PostgreSQL operation failed. Check server diagnostics for this stage.'
        # SQLSTATE is a fixed five-character code, never arbitrary server text.
        suffix = f' [SQLSTATE {code}]' if code and len(code) == 5 and code.isalnum() else ''
        return reason + suffix
    if isinstance(exc, subprocess.CalledProcessError):
        return 'Windows file permission setup failed. Check access to .local and the icacls utility.'
    if isinstance(exc, PermissionError):
        return 'Windows denied file access. Check permissions on the project .local directory.'
    return 'Local file or process operation failed. Check permissions and executable paths.'


def private_file(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with path.open('x', encoding='utf-8') as stream:
        os.chmod(path, 0o600)
        if os.name == 'nt':
            identity = subprocess.check_output(['whoami'], text=True).strip()
            subprocess.run(['icacls', str(path), '/inheritance:r', '/grant:r',
                            f'{identity}:(F)', '*S-1-5-18:(F)', '*S-1-5-32-544:(F)'],
                           check=True, capture_output=True)
        json.dump(value, stream, ensure_ascii=False, indent=2)


def prepare():
    global STAGE
    if CANDIDATE.exists():
        raise RuntimeError('Candidate config already exists. Use migrate or inspect the existing setup; it was not overwritten.')
    host = input('PostgreSQL host [127.0.0.1]: ').strip() or '127.0.0.1'
    port = input('Port [5432]: ').strip() or '5432'
    admin = input('Administrator [postgres]: ').strip() or 'postgres'
    password = getpass.getpass('PostgreSQL administrator password (hidden): ')
    name = input('New database name [les]: ').strip() or 'les'
    user = input('New application role [les_coordinator]: ').strip() or 'les_coordinator'
    binary = input('PostgreSQL bin directory [C:/Program Files/PostgreSQL/18/bin]: ').strip() or 'C:/Program Files/PostgreSQL/18/bin'
    app_password = secrets.token_urlsafe(40)
    STAGE = 'connecting to PostgreSQL as administrator'
    with psycopg.connect(dbname='postgres', host=host, port=port, user=admin,
                         password=password, connect_timeout=10, autocommit=True) as connection:
        STAGE = 'checking existing roles and databases'
        if connection.execute('SELECT 1 FROM pg_roles WHERE rolname=%s', [user]).fetchone():
            raise RuntimeError('Application role already exists. Choose a new role; existing roles are not modified.')
        if connection.execute('SELECT 1 FROM pg_database WHERE datname=%s', [name]).fetchone():
            raise RuntimeError('Database already exists. Choose a new database; existing data is not modified.')
        config = {'LES_DB_BACKEND': 'postgresql', 'POSTGRES_DB': name, 'POSTGRES_USER': user,
                  'POSTGRES_PASSWORD': app_password, 'POSTGRES_HOST': host, 'POSTGRES_PORT': port,
                  'POSTGRES_SSLMODE': 'prefer', 'LES_PG_BIN': binary}
        # Save the generated secret before creating the role, so a later failure
        # cannot leave a role whose password is unknown.
        STAGE = 'saving private application configuration'
        private_file(CANDIDATE, config)
        STAGE = 'creating application role'
        connection.execute(sql.SQL('CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD {}').format(
            sql.Identifier(user), sql.Literal(app_password)))
        STAGE = 'creating application database'
        connection.execute(sql.SQL('CREATE DATABASE {} OWNER {} ENCODING {} TEMPLATE template0').format(
            sql.Identifier(name), sql.Identifier(user), sql.Literal('UTF8')))
    print('PostgreSQL prepared. SQLite is still active. Candidate credentials saved privately in .local.')


def manage(arguments, env):
    result = subprocess.run([sys.executable, str(ROOT / 'coordinator/manage.py'), *arguments],
                            cwd=ROOT, env=env, capture_output=True, text=True, encoding='utf-8', errors='replace')
    if result.returncode:
        # Tool output can contain connection details. Keep failures private.
        raise RuntimeError('Management command failed: ' + arguments[0] + '. Active configuration was not switched.')
    print(result.stdout.strip())
    return result.stdout.strip()


def migrate():
    if not CANDIDATE.is_file():
        raise RuntimeError('Run prepare first.')
    if ACTIVE.exists() and json.loads(ACTIVE.read_text(encoding='utf-8-sig')).get('LES_DB_BACKEND') == 'postgresql':
        raise RuntimeError('PostgreSQL is already active. No import was attempted.')
    for port in (8000, 8001):
        with socket.socket() as sock:
            sock.settimeout(.3)
            if sock.connect_ex(('127.0.0.1', port)) == 0:
                raise RuntimeError('Stop Django before migration (port 8000 or 8001 is still listening).')
    if input('Stop Django, Recovery, Automation and Backup tasks. Type STOPPED to confirm: ') != 'STOPPED':
        raise RuntimeError('Migration cancelled; SQLite unchanged.')
    sqlite_env = os.environ.copy()
    sqlite_env.update(LES_DB_BACKEND='sqlite', PYTHONIOENCODING='utf-8')
    manage(['migrate', '--check'], sqlite_env)
    source_path = manage(['shell', '-c', 'from django.db import connection; print(connection.settings_dict["NAME"])'], sqlite_env).splitlines()[-1]
    receipt = json.loads(RECEIPT.read_text(encoding='utf-8')) if RECEIPT.exists() else None
    snapshot = receipt['snapshot'] if receipt else manage(['backup_state'], sqlite_env).splitlines()[-1]
    pg_env = os.environ.copy()
    # Environment overrides must not accidentally send an import to another DB.
    for key in list(pg_env):
        if key.startswith('POSTGRES_') or key.startswith('LES_DB_'):
            del pg_env[key]
    pg_env.update(LES_DB_CONFIG=str(CANDIDATE), PYTHONIOENCODING='utf-8')
    manage(['migrate', '--noinput'], pg_env)
    manage(['import_sqlite', snapshot, '--confirm-offline'] + (['--verify-only'] if receipt else []), pg_env)
    if not receipt:
        private_file(RECEIPT, {'snapshot': snapshot})
    # Refuse cutover if SQLite changed since the saved snapshot, including a retry
    # after the user restarted the old coordinator following an earlier failure.
    manage(['import_sqlite', source_path, '--confirm-offline', '--verify-only'], pg_env)
    manage(['check', '--database', 'default'], pg_env)
    manage(['backup_state'], pg_env)
    if ACTIVE.exists():
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')
        shutil.copy2(ACTIVE, ACTIVE.with_name(f'database.before-postgres-{stamp}.json'))
    staged = ACTIVE.with_suffix('.new.json')
    private_file(staged, json.loads(CANDIDATE.read_text(encoding='utf-8')))
    os.replace(staged, ACTIVE)
    print('PostgreSQL is now configured for every coordinator process. Start the stopped services. SQLite and its backup were retained.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('prepare', 'migrate'))
    args = parser.parse_args()
    try:
        prepare() if args.action == 'prepare' else migrate()
    except (psycopg.Error, OSError, subprocess.SubprocessError) as exc:
        print(f'Failed at stage: {STAGE}. {safe_error(exc)} No password was logged.', file=sys.stderr)
        raise SystemExit(1)
    except (RuntimeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)

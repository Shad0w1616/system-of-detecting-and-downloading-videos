"""Shared database configuration for web, management commands and scheduled tasks."""
import json
import os
from pathlib import Path
from django.core.exceptions import ImproperlyConfigured


def configuration(base_dir):
    path = Path(os.environ.get('LES_DB_CONFIG', base_dir.parent / '.local/database.json'))
    values = {}
    if path.exists():
        try:
            values = json.loads(path.read_text(encoding='utf-8-sig'))
            if not isinstance(values, dict):
                raise ValueError()
        except (OSError, ValueError):
            raise ImproperlyConfigured('Invalid database configuration file.') from None
    def value(name, default=''):
        return os.environ.get(name, values.get(name, default))
    backend = value('LES_DB_BACKEND', 'postgresql' if value('POSTGRES_DB') else 'sqlite')
    if backend == 'sqlite':
        db = {'ENGINE': 'django.db.backends.sqlite3',
              'NAME': value('LES_SQLITE_PATH', str(base_dir / 'db.sqlite3')),
              'OPTIONS': {'transaction_mode': 'IMMEDIATE', 'timeout': 20}}
    elif backend == 'postgresql':
        if not value('POSTGRES_DB') or not value('POSTGRES_USER'):
            raise ImproperlyConfigured('PostgreSQL requires POSTGRES_DB and POSTGRES_USER.')
        db = {'ENGINE': 'django.db.backends.postgresql', 'NAME': value('POSTGRES_DB'),
              'USER': value('POSTGRES_USER'), 'PASSWORD': value('POSTGRES_PASSWORD'),
              'HOST': value('POSTGRES_HOST', '127.0.0.1'), 'PORT': value('POSTGRES_PORT', '5432'),
              'CONN_MAX_AGE': 60, 'CONN_HEALTH_CHECKS': True,
              'OPTIONS': {'connect_timeout': 10, 'sslmode': value('POSTGRES_SSLMODE', 'prefer')}}
    else:
        raise ImproperlyConfigured('LES_DB_BACKEND must be sqlite or postgresql.')
    return {'default': db}, value('LES_PG_BIN')

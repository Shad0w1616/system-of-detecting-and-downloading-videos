"""Isolated file-backed SQLite for concurrent LiveServer acceptance tests."""
from coordinator.settings import *
import tempfile
import uuid
from pathlib import Path


# Never inherit the working database backend here.  In particular, a checkout
# configured for PostgreSQL on Windows is also visible from WSL, where
# 127.0.0.1 names a different host.  The concurrent acceptance fixture needs a
# local file-backed SQLite database regardless of the production configuration.
test_database = str(Path(tempfile.gettempdir()) / f'les-test-{uuid.uuid4().hex}.sqlite3')
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': test_database,
        'TEST': {'NAME': test_database},
        'OPTIONS': {'transaction_mode': 'IMMEDIATE', 'timeout': 20},
    },
}

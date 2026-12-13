import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import shutil
import signal
import sqlite3
import subprocess
import ssl
import sys
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, build_opener, HTTPRedirectHandler, HTTPSHandler

from .media import Cancelled, DiskFull, Downloader, digest
from .throttle import Throttle
from .transport import Transport
from . import __version__
from .telemetry import Sampler
from .attempt_journal import AttemptJournal

LOG = logging.getLogger('agent')


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # Never forward the agent credential to a redirect target.


class API:
    def __init__(self, base, worker, token, ca_file=None):
        self.base = f'{base.rstrip("/")}/api/workers/{worker}'
        self.token = token
        context = ssl.create_default_context()
        if ca_file:
            context.load_verify_locations(cafile=ca_file)
        self.opener = build_opener(NoRedirect(), HTTPSHandler(context=context))

    def post(self, endpoint, data):
        raise RuntimeError("Unavailable in the public portfolio edition.")


class Journal:
    def __init__(self, path):
        if sys.platform != 'linux':
            raise RuntimeError('The agent is supported only on Linux')
        import fcntl
        self.lock = open(str(path) + '.lock', 'a+b')
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.lock.close()
            raise RuntimeError('Another agent is using this worker journal') from None
        self.db = sqlite3.connect(path)
        self.db.execute('CREATE TABLE IF NOT EXISTS results (job INTEGER, identifier INTEGER, body TEXT, PRIMARY KEY(job, identifier))')

    def put(self, job, result):
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO results VALUES (?, ?, ?)', (job, result['external_id'], json.dumps(result)))

    def get(self, job, identifier):
        row = self.db.execute('SELECT body FROM results WHERE job=? AND identifier=?', (job, identifier)).fetchone()
        return json.loads(row[0]) if row else None

    def delete(self, job, identifier):
        with self.db:
            self.db.execute('DELETE FROM results WHERE job=? AND identifier=?', (job, identifier))

    def close(self):
        self.db.close()
        self.lock.close()


def journal_result_is_valid(result, root):
    """Never replay a successful result unless its local file still verifies."""
    if result.get('status') not in ('completed', 'skipped'):
        return True
    info = result.get('file_info')
    if not isinstance(info, dict) or set(info) != {'local_path', 'size', 'sha256', 'mime_type'}:
        return False
    try:
        root = Path(root).resolve()
        path = Path(info['local_path']).resolve()
        return (path.is_relative_to(root) and path.is_file()
                and path.stat().st_size == info['size']
                and info['mime_type'] == 'video/mp4'
                and digest(path) == info['sha256'])
    except (OSError, TypeError, ValueError):
        return False


def process_chunk(api, response, root, journal, args, shutdown):
    raise RuntimeError("Unavailable in the public portfolio edition.")


def main():
    raise SystemExit("LES portfolio edition. Runtime is disabled.")


if __name__ == '__main__':
    main()

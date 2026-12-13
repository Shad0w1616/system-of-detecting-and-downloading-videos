"""Durable, thread-safe attempt outbox; acknowledgements remove only sent events."""
from datetime import datetime, timezone
import json
import sqlite3
import threading
import uuid


class AttemptJournal:
    def __init__(self, path):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute('CREATE TABLE IF NOT EXISTS outbox (id TEXT PRIMARY KEY, body TEXT)')
        self.db.execute('CREATE TABLE IF NOT EXISTS active (key TEXT PRIMARY KEY, body TEXT)')
        with self.db:
            for key, body in self.db.execute('SELECT key, body FROM active').fetchall():
                data = json.loads(body)
                self._append({**data, 'state': 'interrupted', 'error_code': 'AGENT_RESTART'})
            self.db.execute('DELETE FROM active')

    def _append(self, data):
        event = {**data, 'event_id': str(uuid.uuid4()), 'at': datetime.now(timezone.utc).isoformat()}
        self.db.execute('INSERT INTO outbox VALUES (?, ?)', (event['event_id'], json.dumps(event)))

    def record(self, chunk, identifier, number, state, error_code='', metadata=None):
        data = {'chunk_id': chunk['id'], 'lease_attempt': chunk['attempt'],
                'external_id': identifier, 'number': number, 'state': state, 'error_code': error_code}
        if metadata is not None:
            data['metadata'] = metadata
        key = json.dumps([chunk['id'], chunk['attempt'], identifier, number])
        with self.lock, self.db:
            self._append(data)
            if state in ('started', 'checking', 'found', 'download_queued', 'downloading', 'verifying', 'retry_wait', 'rate_limited'):
                self.db.execute('INSERT OR REPLACE INTO active VALUES (?, ?)', (key, json.dumps(data)))
            else:
                self.db.execute('DELETE FROM active WHERE key=?', (key,))

    def flush(self, api, extended_states=True, material_metadata=False):
        with self.lock:
            rows = self.db.execute('SELECT id, body FROM outbox ORDER BY rowid LIMIT 100').fetchall()
        if not rows:
            return
        events = [json.loads(row[1]) for row in rows]
        if not material_metadata:
            events = [{k: v for k, v in event.items() if k != 'metadata'} for event in events]
        if not extended_states:
            # Older coordinators understand only attempt boundaries. A downgrade
            # must not leave a new intermediate event blocking the whole outbox.
            events = [event for event in events if event['state'] not in
                      ('checking', 'found', 'download_queued', 'downloading', 'verifying', 'retry_wait', 'rate_limited')]
            for event in events:
                if event['state'] == 'cancelled':
                    event['state'] = 'interrupted'
                elif event['state'] == 'skipped':
                    event['state'] = 'completed'
        answer = api.post('attempt-events', {'events': events}) if events else {'accepted': 0}
        if answer.get('accepted') != len(events):
            raise ValueError('Invalid attempt acknowledgement')
        with self.lock, self.db:
            self.db.executemany('DELETE FROM outbox WHERE id=?', [(row[0],) for row in rows])

    def close(self):
        self.db.close()

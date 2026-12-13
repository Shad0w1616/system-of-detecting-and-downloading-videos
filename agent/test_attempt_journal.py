from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock
from .attempt_journal import AttemptJournal


class AttemptJournalTests(unittest.TestCase):
    def test_intermediate_states_survive_restart_and_downgrade(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'attempts.sqlite3'
            journal = AttemptJournal(path)
            chunk = {'id': 1, 'attempt': 1}
            for state in ('started', 'checking', 'found', 'rate_limited'):
                journal.record(chunk, 42, 1, state)
            journal.close()
            journal = AttemptJournal(path)
            api = Mock()
            api.post.return_value = {'accepted': 2}
            journal.flush(api, extended_states=False)
            self.assertEqual([e['state'] for e in api.post.call_args.args[1]['events']], ['started', 'interrupted'])
            self.assertEqual(journal.db.execute('SELECT count(*) FROM outbox').fetchone()[0], 0)
            journal.close()

    def test_restart_and_lost_ack_keep_events(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'attempts.sqlite3'
            journal = AttemptJournal(path)
            journal.record({'id': 1, 'attempt': 2}, 42, 1, 'started')
            journal.close()
            journal = AttemptJournal(path)
            api = Mock()
            api.post.side_effect = OSError('offline')
            with self.assertRaises(OSError):
                journal.flush(api)
            events = api.post.call_args.args[1]['events']
            self.assertEqual([e['state'] for e in events], ['started', 'interrupted'])
            self.assertEqual(events[-1]['error_code'], 'AGENT_RESTART')
            api.post.side_effect = None
            api.post.return_value = {'accepted': 2}
            journal.flush(api)
            self.assertEqual(api.post.call_args.args[1]['events'], events)
            calls = api.post.call_count
            journal.flush(api)
            self.assertEqual(api.post.call_count, calls)
            journal.close()

import io
import json
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from .media import Downloader, Cancelled, MediaDenied
from .attempt_journal import AttemptJournal
from .__main__ import Journal, process_chunk


class MetadataTests(unittest.TestCase):
    def test_snapshot_includes_retained_segments_during_container_rebuild(self):
        with tempfile.TemporaryDirectory() as temp:
            downloader = Downloader(temp, 'ffmpeg', 'ffprobe', threading.Event())
            directory = Path(temp) / '123' / '123'
            cache = directory / '.hls-cache'
            cache.mkdir(parents=True)
            (cache / 'segment.part').write_bytes(b'x' * 3800)
            (directory / 'video.part.mp4').write_bytes(b'x' * 20)
            downloader.mark(123, 'downloading')
            self.assertEqual(downloader.snapshot()[0]['bytes'], 3800)
            (directory / 'video.part.mp4').write_bytes(b'x' * 4000)
            self.assertEqual(downloader.snapshot()[0]['bytes'], 4000)
            for status in ('checking', 'retry_wait', 'download_queued'):
                downloader.mark(123, status, 2)
                entry = downloader.snapshot(progress_details=True)[0]
                self.assertEqual(entry['bytes'], 4000)
                self.assertEqual(entry['assembled_bytes'], 4000)
                self.assertEqual(entry['cached_bytes'], 3800)
            (directory / 'video.part.mp4').write_bytes(b'x' * 10)
            entry = downloader.snapshot(progress_details=True)[0]
            self.assertEqual(entry['bytes'], 3800)
            self.assertEqual(entry['assembled_bytes'], 10)
            self.assertNotIn('assembled_bytes', downloader.snapshot()[0])

    def test_found_failure_and_interruption_keep_metadata(self):
        for error, expected in [(RuntimeError('tool failed'), 'failed'), (MediaDenied(), 'forbidden'), (Cancelled(), 'found')]:
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as temp:
                journal = AttemptJournal(Path(temp) / 'outbox.db')
                downloader = Downloader(temp, 'ffmpeg', 'ffprobe', threading.Event(), retries=0,
                    worker_id=2, worker_name='VM1', extended_states=True,
                    attempt_callback=lambda *event: journal.record({'id': 10, 'attempt': 2}, *event))
                with patch('agent.media.urlopen', return_value=io.BytesIO(b'<title>Film</title><script>{"contentUrl":"https://example.org/main.m3u8"}</script>')), patch.object(downloader, 'run', side_effect=error):
                    if expected == 'found':
                        with self.assertRaises(Cancelled):
                            downloader.process(123)
                    else:
                        result = downloader.process(123)
                        self.assertEqual(result['title'], 'Film')
                        self.assertEqual(result['source_url'], 'https://kinescope.io/123')
                        self.assertTrue(result['discovered_at'])
                metadata = json.loads((Path(temp) / '123/123/metadata.json').read_text(encoding='utf-8'))
                self.assertEqual(metadata['status'], expected)
                self.assertEqual(metadata['worker_name'], 'VM1')
                self.assertEqual(metadata['hls_url'], 'https://example.org/main.m3u8')
                journal.close()
                journal = AttemptJournal(Path(temp) / 'outbox.db')
                api = Mock()
                api.post.side_effect = lambda endpoint, data: {'accepted': len(data['events'])}
                journal.flush(api, material_metadata=True)
                found = [e for e in api.post.call_args.args[1]['events'] if e['state'] == 'found'][0]
                self.assertEqual(found['metadata']['title'], 'Film')
                journal.close()

    def test_old_coordinator_does_not_receive_new_metadata_fields(self):
        with tempfile.TemporaryDirectory() as temp:
            journal = AttemptJournal(Path(temp) / 'outbox.db')
            journal.record({'id': 1, 'attempt': 1}, 100, 1, 'found', metadata={'title': 'Secret'})
            api = Mock()
            api.post.return_value = {'accepted': 1}
            journal.flush(api)
            self.assertNotIn('metadata', api.post.call_args.args[1]['events'][0])
            journal.close()

    @unittest.skipUnless(sys.platform == 'linux', 'Linux agent journal')
    def test_retry_new_job_ignores_old_failed_result_and_respects_checkpoint(self):
        with tempfile.TemporaryDirectory() as temp:
            journal = Journal(Path(temp) / 'results.db')
            journal.put(1, {'external_id': 101, 'status': 'failed'})
            response = {'chunk': {'id': 2, 'job_id': 2, 'attempt': 1, 'range_start': 100, 'next_id': 101,
                'range_end': 102, 'confirmed_ids': [102], 'lease_expires_at': (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat()},
                'config': {'threads': 1, 'min_free_space_gb': 0}}
            api = Mock()
            api.post.side_effect = lambda endpoint, data: ({'command': 'done'} if data['results'] else
                {'command': 'continue', 'lease_expires_at': response['chunk']['lease_expires_at']})
            with patch.object(Downloader, 'process', return_value={'external_id': 101, 'status': 'completed'}) as process:
                process_chunk(api, response, Path(temp), journal,
                    SimpleNamespace(ffmpeg='', ffprobe='', retries=0, max_parallel=1), threading.Event())
                process.assert_called_once_with(101)
            self.assertEqual(journal.get(1, 101)['status'], 'failed')
            self.assertEqual(journal.get(2, 101)['status'], 'completed')
            journal.close()

from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import tempfile
import threading
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from .__main__ import API, Journal, journal_result_is_valid, process_chunk
from .media import Downloader, extract, digest


class AgentTests(unittest.TestCase):
    def test_journal_replay_requires_existing_verified_file(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            video = root / '123' / '123' / 'video.mp4'
            video.parent.mkdir(parents=True)
            video.write_bytes(b'valid-video')
            result = {'external_id': 123, 'status': 'completed', 'file_info': {
                'local_path': str(video), 'size': video.stat().st_size,
                'sha256': digest(video), 'mime_type': 'video/mp4'}}
            self.assertTrue(journal_result_is_valid(result, root))
            video.write_bytes(b'corrupt-xxx')
            self.assertFalse(journal_result_is_valid(result, root))
            video.unlink()
            self.assertFalse(journal_result_is_valid(result, root))

    def test_media_tool_diagnostics_are_bounded_and_hide_urls(self):
        with tempfile.TemporaryDirectory() as temp:
            downloader = Downloader(temp, 'ffmpeg', 'ffprobe', threading.Event())
            script = "import sys; sys.stderr.write('x'*100000 + '\\nInvalid data https://example.org/media?token=secret\\n'); sys.exit(7)"
            with self.assertRaises(RuntimeError) as caught:
                downloader.run([sys.executable, '-c', script])
            message = str(caught.exception)
            self.assertIn('exit=7', message)
            self.assertIn('Invalid data', message)
            self.assertNotIn('token=secret', message)
            self.assertLess(len(message), 6200)
            self.assertEqual(downloader.run([sys.executable, '-c', "print('{}')"] ).strip(), b'{}')

    def test_activity_snapshot_and_cleanup(self):
        with tempfile.TemporaryDirectory() as temp:
            downloader = Downloader(temp, 'ffmpeg', 'ffprobe', threading.Event())
            part = Path(temp) / '123' / '123' / 'video.part.mp4'
            part.parent.mkdir(parents=True)
            part.write_bytes(b'12345')
            downloader.mark(123, 'found', 2, {'title': 'Test title'})
            downloader.mark(123, 'downloading', 2)
            self.assertEqual(downloader.snapshot(), [{'external_id': 123, 'status': 'downloading', 'attempt': 2,
                                                       'title': 'Test title', 'bytes': 5}])
            with patch.object(downloader, '_process', side_effect=RuntimeError('test')):
                with self.assertRaises(RuntimeError):
                    downloader.process(123)
            self.assertEqual(downloader.snapshot(), [])

    def test_api_tls_keeps_verification_enabled(self):
        import ssl
        with patch('agent.__main__.HTTPSHandler') as handler:
            API('https://example.org', 1, 'test')
            context = handler.call_args.kwargs['context']
            self.assertTrue(context.check_hostname)
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)

    def test_api_loads_explicit_ca(self):
        with patch('agent.__main__.ssl.create_default_context') as factory:
            API('https://example.org', 1, 'test', '/etc/les-agent/coordinator-ca.crt')
            factory.return_value.load_verify_locations.assert_called_once_with(cafile='/etc/les-agent/coordinator-ca.crt')

    def test_api_rejects_missing_ca(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(OSError):
                API('https://example.org', 1, 'test', str(Path(temp) / 'missing.crt'))

    def test_extract_player_options(self):
        source = '<title>A &amp; B</title><script>var playerOptions = {"playlist":[{"sources":{"hls":{"src":"https://kinescope.io/abc/master.m3u8"}}}]};</script>'
        self.assertEqual(extract(source, 'https://kinescope.io/1'), ('A & B', 'https://kinescope.io/abc/master.m3u8'))

    def test_extract_jsonld_and_reject_missing(self):
        self.assertEqual(extract('<script>{"contentUrl":"/abc/master.m3u8"}</script>', 'https://kinescope.io/1')[1], 'https://kinescope.io/abc/master.m3u8')
        with self.assertRaises(ValueError):
            extract('<script>{"contentUrl":"file:///video.m3u8"}</script>', 'https://kinescope.io/1')

    @unittest.skipUnless(sys.platform == 'linux', 'Journal locking is Linux-only')
    def test_journal_survives_restart(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'results.sqlite3'
            journal = Journal(path)
            with self.assertRaises(RuntimeError):
                Journal(path)
            result = {'external_id': 1, 'status': 'not_found'}
            journal.put(5, result)
            journal.close()
            journal = Journal(path)
            self.assertEqual(journal.get(5, 1), result)
            self.assertIsNone(journal.get(6, 1))
            journal.close()

    @unittest.skipUnless(sys.platform == 'linux', 'Journal locking is Linux-only')
    def test_stop_command_prevents_new_downloads(self):
        with tempfile.TemporaryDirectory() as temp:
            journal = Journal(Path(temp) / 'journal.sqlite3')
            response = {'chunk': {'id': 1, 'job_id': 1, 'attempt': 1, 'range_start': 0, 'range_end': 10,
                'confirmed_ids': [], 'lease_expires_at': (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat()},
                'config': {'threads': 1, 'min_free_space_gb': 0}}
            from unittest.mock import Mock
            api = Mock()
            api.post.return_value = {'command': 'stop'}
            with patch.object(Downloader, 'process') as process:
                process_chunk(api, response, Path(temp), journal,
                    SimpleNamespace(ffmpeg='ffmpeg', ffprobe='ffprobe', retries=0, max_parallel=1), threading.Event())
                process.assert_not_called()
            journal.close()

    def test_status_classification(self):
        with tempfile.TemporaryDirectory() as temp:
            downloader = Downloader(temp, 'ffmpeg', 'ffprobe', threading.Event(), retries=0)
            for code, status in [(404, 'not_found'), (403, 'forbidden'), (500, 'failed')]:
                with patch('agent.media.urlopen', side_effect=HTTPError('https://kinescope.io/1', code, 'test', {}, None)):
                    result = downloader.process(code)
                    self.assertEqual(result['status'], status)
                    self.assertEqual(result['error_code'], f'HTTP_{code}')

    def test_download_publish_and_cache(self):
        with tempfile.TemporaryDirectory() as temp:
            downloader = Downloader(temp, 'ffmpeg', 'ffprobe', threading.Event(), retries=0)
            def media_tool(command):
                if command[0] == 'ffmpeg':
                    Path(command[-1]).write_bytes(b'test-video-bytes')
                    return b''
                return json.dumps({'streams': [{'codec_type': 'video'}], 'format': {'duration': '1'}}).encode()
            with patch('agent.media.urlopen', return_value=io.BytesIO(b'<script>{"contentUrl":"https://kinescope.io/abc/master.m3u8"}</script>')), patch.object(downloader, 'run', side_effect=media_tool):
                result = downloader.process(123)
                self.assertEqual(result['status'], 'completed')
                self.assertEqual(result['file_info']['size'], len(b'test-video-bytes'))
            video = Path(temp) / '123' / '123' / 'video.mp4'
            metadata = json.loads(video.with_name('metadata.json').read_text())
            self.assertEqual(metadata['sha256'], digest(video))
            with patch('agent.media.urlopen', side_effect=AssertionError('No second download')):
                self.assertEqual(downloader.process(123), result)

    def test_crash_between_video_and_metadata_is_safely_reprocessed(self):
        with tempfile.TemporaryDirectory() as temp:
            downloader = Downloader(temp, 'ffmpeg', 'ffprobe', threading.Event(), retries=0)
            def media_tool(command):
                if command[0] == 'ffmpeg':
                    Path(command[-1]).write_bytes(b'complete-video')
                    return b''
                return json.dumps({'streams': [{'codec_type': 'video'}], 'format': {'duration': '1'}}).encode()
            from . import media
            original = media.atomic_json
            calls = 0
            def fail_final(path, body):
                nonlocal calls
                calls += 1
                if calls == 2:
                    raise OSError('simulated metadata publication failure')
                return original(path, body)
            page = io.BytesIO(b'<script>{"contentUrl":"https://kinescope.io/abc/master.m3u8"}</script>')
            with patch('agent.media.urlopen', return_value=page), patch.object(downloader, 'run', side_effect=media_tool), \
                    patch('agent.media.atomic_json', side_effect=fail_final):
                self.assertEqual(downloader.process(321)['status'], 'failed')
            video = Path(temp) / '321' / '321' / 'video.mp4'
            self.assertTrue(video.exists())
            with patch('agent.media.urlopen', return_value=io.BytesIO(
                    b'<script>{"contentUrl":"https://kinescope.io/abc/master.m3u8"}</script>')), \
                    patch.object(downloader, 'run', side_effect=media_tool):
                self.assertEqual(downloader.process(321)['status'], 'completed')
            self.assertEqual(json.loads(video.with_name('metadata.json').read_text())['sha256'], digest(video))

    @unittest.skipUnless(sys.platform == 'linux', 'Journal locking is Linux-only')
    def test_chunk_reports_saved_result_and_finishes(self):
        with tempfile.TemporaryDirectory() as temp:
            journal = Journal(Path(temp) / 'journal.sqlite3')
            journal.put(1, {'external_id': 0, 'status': 'not_found'})
            response = {'chunk': {'id': 1, 'job_id': 1, 'attempt': 1, 'range_start': 0, 'range_end': 0,
                                  'confirmed_ids': [], 'lease_expires_at': (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat()},
                        'config': {'threads': 1, 'min_free_space_gb': 0}}
            class FakeAPI:
                def post(self, endpoint, data):
                    if data['results']:
                        return {'command': 'done'}
                    return {'command': 'continue', 'lease_expires_at': response['chunk']['lease_expires_at']}
            with patch.object(Downloader, 'process', side_effect=AssertionError('Already journaled')):
                process_chunk(FakeAPI(), response, Path(temp), journal,
                              SimpleNamespace(ffmpeg='ffmpeg', ffprobe='ffprobe', retries=0, max_parallel=1), threading.Event())
            journal.close()


if __name__ == '__main__':
    unittest.main()

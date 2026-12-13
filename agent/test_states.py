import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from .media import Downloader, Cancelled, DiskFull


class StateTests(unittest.TestCase):
    def test_found_and_verified_cache_skip(self):
        with tempfile.TemporaryDirectory() as temp:
            events = []
            downloader = Downloader(temp, 'ffmpeg', 'ffprobe', threading.Event(), retries=0,
                                    extended_states=True, attempt_callback=lambda *e: events.append(e))
            def tool(command):
                if command[0] == 'ffmpeg':
                    Path(command[-1]).write_bytes(b'media')
                    return b''
                return json.dumps({'streams': [{'codec_type': 'video'}], 'format': {'duration': '1'}}).encode()
            with patch('agent.media.urlopen', return_value=io.BytesIO(b'<script>{"contentUrl":"https://example.org/master.m3u8"}</script>')), patch.object(downloader, 'run', side_effect=tool):
                self.assertEqual(downloader.process(1)['status'], 'completed')
            self.assertEqual([e[2] for e in events], ['started', 'checking', 'found', 'download_queued', 'downloading', 'verifying', 'completed'])
            with patch('agent.media.urlopen', side_effect=AssertionError('cache must not download')):
                result = downloader.process(1)
            self.assertEqual(result['status'], 'skipped')
            self.assertEqual(result['error_code'], 'ALREADY_DOWNLOADED')
            self.assertEqual(events[-1][2], 'skipped')
            Path(result['file_info']['local_path']).write_bytes(b'corrupt')
            with patch('agent.media.urlopen', side_effect=HTTPError('unused', 403, '', {}, None)):
                self.assertEqual(downloader.process(1)['status'], 'forbidden')

    def test_rate_limit_then_cancel_has_distinct_history(self):
        with tempfile.TemporaryDirectory() as temp:
            stop, events = threading.Event(), []
            def callback(*event):
                events.append(event)
                if event[2] == 'rate_limited':
                    stop.set()
            downloader = Downloader(temp, '', '', stop, retries=2, extended_states=True, attempt_callback=callback)
            downloader.cancel_reason = 'USER_STOP'
            with patch('agent.media.urlopen', side_effect=HTTPError('unused', 429, '', {'Retry-After': '30'}, None)):
                with self.assertRaises(Cancelled):
                    downloader.process(1)
            self.assertEqual([e[2] for e in events], ['started', 'checking', 'rate_limited', 'cancelled'])
            self.assertEqual(events[-1][3], 'USER_STOP')
            self.assertEqual(downloader.snapshot(), [])

    def test_disk_reserve_is_interruption_not_user_cancellation(self):
        with tempfile.TemporaryDirectory() as temp:
            events = []
            downloader = Downloader(temp, '', '', threading.Event(), extended_states=True,
                                    attempt_callback=lambda *e: events.append(e))
            with patch.object(downloader, 'check', side_effect=DiskFull()):
                with self.assertRaises(DiskFull):
                    downloader.process(1)
            self.assertEqual(events[-1][2:], ('interrupted', 'DISK_RESERVE'))

    def test_real_disk_reserve_check_stops_before_download(self):
        with tempfile.TemporaryDirectory() as temp:
            downloader = Downloader(temp, '', '', threading.Event(), reserve=101)
            usage = type('Usage', (), {'free': 100})()
            with patch('agent.media.shutil.disk_usage', return_value=usage), self.assertRaises(DiskFull):
                downloader.check()

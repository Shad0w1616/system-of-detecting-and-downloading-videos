import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
import time
from concurrent.futures import ThreadPoolExecutor
from agent.media import Cancelled

from agent.media import Downloader, digest
from agent.throttle import Throttle
from agent.transport import Transport
from .mock_source import generate_media, running_source


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'Install FFmpeg for HLS acceptance tests')
class RealHLSTests(unittest.TestCase):
    def test_interrupted_ffmpeg_resumes_segment_after_agent_restart(self):
        with tempfile.TemporaryDirectory() as temp:
            media, output = Path(temp) / 'source', Path(temp) / 'videos'
            output.mkdir()
            generate_media(media, detailed=True)
            with running_source(media) as source:
                source.interrupt_segment = True
                source.interrupt_bytes = 128 * 1024
                self.assertTrue(all(p.stat().st_size > source.interrupt_bytes for p in media.glob('*.ts')))
                stop = threading.Event()
                transport = Transport(Throttle(stop, {'page': 100, 'media': 100}), 2, allow_private=True)
                downloader = Downloader(output, 'ffmpeg', 'ffprobe', stop, retries=0, transport=transport,
                                        source_base=f'http://127.0.0.1:{source.server_port}')
                with ThreadPoolExecutor(max_workers=1) as pool:
                    pending = pool.submit(downloader.process, 1)
                    self.assertTrue(source.segment_started.wait(10))
                    deadline = time.monotonic() + 5
                    cache_dir = output / '1' / '1' / '.hls-cache'
                    # Wait for segment bytes (playlist files are complete already).
                    while time.monotonic() < deadline:
                        if any(not json.loads(p.read_text()).get('complete') and p.with_suffix('.part').stat().st_size > 0
                               for p in cache_dir.glob('*.json')):
                            break
                        time.sleep(.01)
                    else:
                        self.fail('No partial segment persisted before cancellation')
                    stop.set()
                    # Leave upstream blocked long enough for FFmpeg cancellation.
                    with self.assertRaises(Cancelled):
                        pending.result(timeout=15)
                    source.release_segment.set()
                self.assertFalse((output / '1' / '1' / 'video.mp4').exists())
                stop = threading.Event()
                restarted = Downloader(output, 'ffmpeg', 'ffprobe', stop, retries=0,
                    transport=Transport(Throttle(stop, {'page': 100, 'media': 100}), 2, allow_private=True),
                    source_base=f'http://127.0.0.1:{source.server_port}', extended_states=True)
                result = restarted.process(1)
                self.assertEqual(result['status'], 'completed', result)
                self.assertTrue(any(path.endswith('.ts') and ranged and not ranged.startswith('bytes=0-')
                                    for path, ranged in source.media_requests))
                video = Path(result['file_info']['local_path'])
                self.assertEqual(digest(video), result['file_info']['sha256'])
                self.assertFalse(video.with_name('.hls-cache').exists())
                skipped = restarted.process(1)
                self.assertEqual(skipped['status'], 'skipped')
                self.assertEqual(skipped['error_code'], 'ALREADY_DOWNLOADED')

    def test_hls_to_mp4_and_cache_without_external_requests(self):
        with tempfile.TemporaryDirectory() as temp:
            media, output = Path(temp) / 'source', Path(temp) / 'videos'
            output.mkdir()
            generate_media(media)
            (media / 'master.m3u8').rename(media / 'high.m3u8')
            (media / 'master.m3u8').write_text(
                '#EXTM3U\n'
                '#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="text",URI="missing-subs.m3u8"\n'
                '#EXT-X-STREAM-INF:BANDWIDTH=100,SUBTITLES="subs"\nmissing-low.m3u8\n'
                '#EXT-X-STREAM-INF:BANDWIDTH=200,SUBTITLES="subs"\nhigh.m3u8\n')
            with running_source(media) as source:
                stop = threading.Event()
                transport = Transport(Throttle(stop, {'page': 100, 'media': 100}), 5, allow_private=True)
                downloader = Downloader(output, 'ffmpeg', 'ffprobe', stop, retries=0, transport=transport,
                                        source_base=f'http://127.0.0.1:{source.server_port}')
                result = downloader.process(1)
                self.assertEqual(result['status'], 'completed', result)
                video = Path(result['file_info']['local_path'])
                self.assertEqual(digest(video), result['file_info']['sha256'])
                info = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_format', '-of', 'json', str(video)]))
                self.assertGreater(float(info['format']['duration']), 2.5)
                requests = dict(source.counts)
                self.assertNotIn('/media/missing-low.m3u8', requests)
                self.assertNotIn('/media/missing-subs.m3u8', requests)
                self.assertEqual(downloader.process(1), result)
                self.assertEqual(dict(source.counts), requests)
                self.assertEqual(downloader.process(2)['status'], 'not_found')
                self.assertEqual(downloader.process(3)['status'], 'forbidden')
                self.assertEqual(downloader.process(7)['status'], 'failed')

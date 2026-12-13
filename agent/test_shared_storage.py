import json
import multiprocessing
from pathlib import Path
import sys
import tempfile
import time
import unittest
import io
import threading
from unittest.mock import patch
from .shared_storage import SharedStorage
from .media import digest


def read_cached_resource(directory, url, result):
    import threading
    from .resource_cache import ResourceCache
    from .transport import Transport
    from .throttle import Throttle
    from .test_resource_cache import read
    cache = ResourceCache(Path(directory), Transport(Throttle(threading.Event(), {'page': 1000, 'media': 1000}),
                           timeout=5, allow_private=True), lambda: None)
    try:
        result.put(read(cache, url))
    except OSError:
        result.put(None)


def hold_lock(root, acquired):
    guard = SharedStorage(root, 'les-storage-test')
    with guard.lock(123, guard.check):
        acquired.set()
        time.sleep(30)


class SharedStorageTests(unittest.TestCase):
    def test_transfer_probes_coalesce_but_cancellation_and_failures_do_not(self):
        from .media import Downloader, Cancelled
        with tempfile.TemporaryDirectory() as temp:
            stop = threading.Event()
            downloader = Downloader(temp, 'ffmpeg', 'ffprobe', stop)
            with patch.object(downloader, 'check') as probe, patch('agent.media.time.monotonic', return_value=1) as clock:
                for _ in range(100):
                    downloader.check_transfer()
                self.assertEqual(probe.call_count, 1)
                stop.set()
                with self.assertRaises(Cancelled):
                    downloader.check_transfer()
                stop.clear()
                clock.return_value = 1.3
                probe.side_effect = OSError('storage unavailable')
                for _ in range(2):
                    with self.assertRaises(OSError):
                        downloader.check_transfer()
                self.assertEqual(probe.call_count, 3)
                probe.side_effect = None
                downloader.check_transfer()
                self.assertEqual(probe.call_count, 4)

    def test_denied_publication_preserves_candidate_and_never_publishes(self):
        from .media import Downloader, Cancelled
        with tempfile.TemporaryDirectory() as temp:
            def deny(_):
                raise Cancelled()
            downloader = Downloader(temp, 'ffmpeg', 'ffprobe', threading.Event(), retries=0, publication_check=deny)
            def run(command):
                if command[0] == 'ffmpeg':
                    Path(command[-1]).write_bytes(b'candidate')
                    return b''
                return b'{"streams":[{"codec_type":"video"}],"format":{"duration":"1"}}'
            body = b'<script>{"contentUrl":"https://example.org/master.m3u8"}</script>'
            with patch('agent.media.urlopen', return_value=io.BytesIO(body)), patch.object(downloader, 'run', side_effect=run):
                with self.assertRaises(Cancelled):
                    downloader.process(123)
            self.assertFalse((Path(temp) / '123/123/video.mp4').exists())
            self.assertEqual((Path(temp) / '123/123/video.part.mp4').read_bytes(), b'candidate')

    def test_different_process_resumes_validated_shared_segment(self):
        from .test_resource_cache import source
        context = multiprocessing.get_context('spawn')
        with tempfile.TemporaryDirectory() as temp, source() as (server, url):
            result = context.Queue()
            try:
                for expected in (None, server.body):
                    process = context.Process(target=read_cached_resource, args=(temp, url, result))
                    process.start()
                    try:
                        self.assertEqual(result.get(timeout=15), expected)
                        process.join(5)
                        self.assertEqual(process.exitcode, 0)
                    finally:
                        if process.is_alive():
                            process.kill()
                        process.join(5)
                self.assertEqual(server.requests[-1]['Range'], 'bytes=32-1023')
                self.assertEqual(server.sent, len(server.body))
            finally:
                result.close()
                result.join_thread()

    def test_missing_wrong_mount_and_unsafe_options_fail_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            marker = root / '.les-storage-id'
            marker.write_text('les-storage-test')
            mounts = root / 'mountinfo'
            guard = SharedStorage(root, 'les-storage-test', '10.0.0.1:/srv/les/shared', mounts)
            mounts.write_text('')
            with self.assertRaises(OSError):
                guard.check()
            line = f'20 10 0:5 / {root} rw - nfs4 10.0.0.1:/srv/les/shared rw,vers=4.2,hard,local_lock=none'
            mounts.write_text(line)
            guard.check()
            for unsafe in (line.replace('hard', 'soft'), line.replace('local_lock=none', 'local_lock=all'), line.replace('nfs4 ', 'ext4 ')):
                mounts.write_text(unsafe)
                with self.assertRaises(OSError):
                    guard.check()
            mounts.write_text(line)
            marker.write_text('wrong-storage')
            with self.assertRaises(OSError):
                guard.check()

    @unittest.skipUnless(sys.platform == 'linux', 'NFS locking uses Linux fcntl')
    def test_process_lock_excludes_another_writer_and_releases_after_crash(self):
        import fcntl
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / '.les-storage-id').write_text('les-storage-test')
            acquired = multiprocessing.Event()
            process = multiprocessing.Process(target=hold_lock, args=(temp, acquired))
            process.start()
            try:
                self.assertTrue(acquired.wait(5))
                with (root / '.locks/123.lock').open('a+b') as stream:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                process.kill()
                process.join(5)
                with SharedStorage(root, 'les-storage-test').lock(123, lambda: None):
                    pass
            finally:
                if process.is_alive():
                    process.kill()
                process.join(5)

    @unittest.skipUnless(sys.platform == 'linux', 'Migration takes Linux file locks')
    def test_migration_verifies_and_never_overwrites_conflicting_video(self):
        from .migrate_storage import migrate
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, destination = root / 'old', root / 'shared'
            destination.mkdir()
            (destination / '.les-storage-id').write_text('les-storage-test')
            video = source / '123/123/video.mp4'
            video.parent.mkdir(parents=True)
            video.write_bytes(b'video')
            meta = video.with_name('metadata.json')
            meta.write_text(json.dumps({'external_id': 123, 'sha256': digest(video)}))
            self.assertEqual(migrate(source, destination, 'les-storage-test')['copied'], 1)
            self.assertEqual(migrate(source, destination, 'les-storage-test')['already_present'], 1)
            target = destination / '123/123/video.mp4'
            target.write_bytes(b'different')
            with self.assertRaises(ValueError):
                migrate(source, destination, 'les-storage-test')
            self.assertEqual(target.read_bytes(), b'different')
            self.assertEqual(video.read_bytes(), b'video')

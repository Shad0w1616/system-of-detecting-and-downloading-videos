"""Persistent HTTP resource cache for HLS retries, with validated byte resumption.

MP4 muxing always starts clean; downloaded segment bytes survive that restart.
Cache identity includes the URL path and requested byte range. No signed URL is
written to metadata. Unverifiable or changed representations are fetched again.
"""
from contextlib import contextmanager
import hashlib
import json
import os
import re
import threading
import time
import logging
from urllib.error import HTTPError
from urllib.parse import urlsplit, urlunsplit


class ResourceCache:
    def __init__(self, root, transport, check):
        self.root, self.transport, self.check = root, transport, check
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.guard = threading.Lock()
        self.locks = {}
        self.prefetched = set()

    @contextmanager
    def open(self, url, headers, cancel=None, prefetch=False):
        def check():
            self.check()
            if cancel is not None and cancel.is_set():
                from .media import Cancelled
                raise Cancelled()
        # Signed query parameters commonly change when the page is reopened.
        # Treat a matching path as a candidate only: If-Range / conditional GET
        # must still validate the representation before any bytes are reused.
        parsed = urlsplit(url)
        stable_url = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, '', ''))
        identity = hashlib.sha256((stable_url + '\n' + headers.get('Range', '')).encode()).hexdigest()
        with self.guard:
            lock = self.locks.setdefault(identity, threading.Lock())
        with lock:
            check()
            session_key = (url, headers.get('Range', ''))
            path, meta = self.root / (identity + '.part'), self.root / (identity + '.json')
            legacy = hashlib.sha256((url + '\n' + headers.get('Range', '')).encode()).hexdigest()
            if not meta.exists() and legacy != identity:
                legacy_path, legacy_meta = self.root / (legacy + '.part'), self.root / (legacy + '.json')
                if legacy_path.exists() and legacy_meta.exists():
                    os.replace(legacy_path, path)
                    os.replace(legacy_meta, meta)
            try:
                saved = json.loads(meta.read_text())
                if not isinstance(saved, dict) or not isinstance(saved.get('headers'), dict):
                    raise ValueError('Invalid cache metadata')
                if type(saved.get('length')) is not int or type(saved.get('start')) is not int or type(saved.get('resource_length')) is not int:
                    raise ValueError('Unknown cache length')
                if not 0 <= saved['start'] <= saved['resource_length'] or not 0 <= saved['length'] <= saved['resource_length']:
                    raise ValueError('Invalid cached range')
                size = path.stat().st_size
                committed = saved.get('committed_bytes', size)
                if type(committed) is not int or not 0 <= committed <= size:
                    raise ValueError('Invalid cache checkpoint')
                # Bytes written after the last durable checkpoint cannot be trusted
                # following a power failure. Keep the verified prefix only.
                if committed < size:
                    with path.open('r+b') as stream:
                        stream.truncate(committed)
                    size = committed
                checksum = saved.get('sha256')
                if size and (not isinstance(checksum, str) or len(checksum) != 64
                             or checksum != self.digest(path)):
                    raise ValueError('Cached resource checksum mismatch')
            except (OSError, ValueError):
                saved, size = {}, 0
            # A one-shot handoff of a fully verified speculative response in this
            # process. Never persisted, never reused after restart or URL changes.
            handoff = session_key in self.prefetched
            self.prefetched.discard(session_key)
            if handoff and saved.get('complete') and size == saved.get('length'):
                with path.open('rb') as stream:
                    yield CachedResponse(stream, None, None, saved, url, check)
                return
            validator = saved.get('validator')
            total = saved.get('length')
            reusable = validator and isinstance(total, int) and 0 < size <= total
            requested = dict(headers)
            if reusable:
                if size == total and saved.get('complete'):
                    requested['If-None-Match' if saved.get('etag') else 'If-Modified-Since'] = validator
                elif size < total:
                    start = saved.get('start', 0) + size
                    requested['Range'] = f'bytes={start}-{saved.get("start", 0) + total - 1}'
                    requested['If-Range'] = validator
                else:
                    reusable = False
            response = None
            try:
                try:
                    response = self.transport.open(url, 'media', requested, cancel=cancel)
                except HTTPError as exc:
                    if exc.code == 304 and reusable and size == total and saved.get('complete'):
                        logging.getLogger(__name__).info('Media cache reused bytes=%s', size)
                        final_url = exc.geturl()
                        exc.close()
                        with path.open('rb') as stream:
                            yield CachedResponse(stream, None, None, saved, final_url, check)
                        return
                    if exc.code != 416 or not reusable:
                        raise
                    exc.close()
                    reusable = False
                    response = self.transport.open(url, 'media', headers, cancel=cancel)
                append = False
                if reusable and size < total and response.status == 206:
                    match = re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)', response.headers.get('Content-Range', ''))
                    current = response.headers.get('ETag') if saved.get('etag') else response.headers.get('Last-Modified')
                    append = bool(match and int(match[1]) == saved.get('start', 0) + size
                                  and int(match[2]) == saved.get('start', 0) + total - 1
                                  and int(match[3]) == saved.get('resource_length')
                                  and current == validator)
                if reusable and not append:
                    # A 200 to If-Range, changed ETag, or malformed 206 cannot be
                    # appended to old bytes. Repeat the original request cleanly.
                    response.close()
                    response = self.transport.open(url, 'media', headers, cancel=cancel)
                if not append:
                    saved = self.describe(response)
                    size = 0
                    # Truncate data before publishing metadata for a new version.
                    with path.open('wb'):
                        pass
                    self.save(meta, saved)
                else:
                    logging.getLogger(__name__).info('Media cache resume offset=%s remaining=%s', size, total - size)
                with path.open('rb') as prefix, path.open('ab') as output:
                    checksum = hashlib.sha256()
                    with path.open('rb') as existing:
                        for block in iter(lambda: existing.read(1024 * 1024), b''):
                            checksum.update(block)
                    last_size, last_time = size, time.monotonic()
                    def checkpoint(block=b'', force=False):
                        nonlocal last_size, last_time
                        checksum.update(block)
                        current = output.tell()
                        now = time.monotonic()
                        if force or current - last_size >= 4 * 1024 * 1024 or now - last_time >= 5:
                            output.flush()
                            os.fsync(output.fileno())
                            saved['committed_bytes'] = current
                            saved['sha256'] = checksum.hexdigest()
                            saved['complete'] = current == saved.get('length')
                            self.save(meta, saved)
                            last_size, last_time = current, now
                    wrapped = CachedResponse(prefix, response, output, saved, response.geturl(), check,
                                             prefix_size=size, checkpoint=checkpoint)
                    try:
                        yield wrapped
                    finally:
                        output.flush()
                        os.fsync(output.fileno())
                        length = saved.get('length')
                        saved['complete'] = (wrapped.eof if length is None else
                                             path.stat().st_size == length and wrapped.transferred == length)
                        checkpoint(force=True)
                        if prefetch and saved['complete']:
                            self.prefetched.add(session_key)
            finally:
                if response is not None:
                    response.close()

    @staticmethod
    def describe(response):
        headers = {k: response.headers[k] for k in ('Content-Type', 'Content-Length', 'Content-Range', 'Accept-Ranges')
                   if response.headers.get(k) is not None}
        length = headers.get('Content-Length')
        length = int(length) if length is not None and length.isdecimal() else None
        start, resource_length = 0, length
        if response.status == 206:
            match = re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)', headers.get('Content-Range', ''))
            if not match or int(match[2]) < int(match[1]) or int(match[2]) >= int(match[3]):
                raise ValueError('Invalid partial media response')
            start, end, resource_length = map(int, match.groups())
            if length is not None and length != end - start + 1:
                raise ValueError('Inconsistent partial media length')
            length = end - start + 1
        etag = response.headers.get('ETag', '')
        strong = etag.startswith('"') and etag.endswith('"')
        validator = etag if strong else response.headers.get('Last-Modified')
        return {'status': response.status, 'headers': headers, 'length': length,
                'resource_length': resource_length, 'start': start, 'validator': validator,
                'etag': strong, 'complete': False}

    @staticmethod
    def save(path, data):
        temp = path.with_suffix('.tmp')
        with temp.open('w', encoding='utf-8') as stream:
            json.dump(data, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)

    @staticmethod
    def digest(path):
        checksum = hashlib.sha256()
        with path.open('rb') as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                checksum.update(block)
        return checksum.hexdigest()


class CachedResponse:
    def __init__(self, prefix, response, output, saved, url, check, prefix_size=None, checkpoint=None):
        self.prefix, self.response, self.output = prefix, response, output
        self.status, self.headers, self.url = saved['status'], saved['headers'], url
        self.remaining = saved['length'] if prefix_size is None else prefix_size
        self.check, self.eof = check, False
        self.expected = saved['length']
        self.transferred = 0
        self.checkpoint = checkpoint

    def geturl(self):
        return self.url

    def read(self, count):
        self.check()
        data = b''
        if self.remaining:
            data = self.prefix.read(min(count, self.remaining))
            self.remaining -= len(data)
        if len(data) < count and self.response is not None:
            requested = count - len(data)
            block = self.response.read(requested)
            if block:
                self.output.write(block)
                if self.checkpoint:
                    self.checkpoint(block)
                data += block
                self.eof = len(block) < requested
            else:
                self.eof = True
        elif self.response is None and not self.remaining:
            self.eof = True
        self.transferred += len(data)
        if self.expected is not None and self.transferred > self.expected:
            raise ValueError('Media exceeds advertised length')
        if self.eof and self.expected is not None and self.transferred != self.expected:
            raise OSError('Incomplete media response')
        return data

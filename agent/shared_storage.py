"""Fail-closed NFS mount checks and cross-process/per-video NFSv4 locks."""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import time


def unescape_mount(value):
    return re.sub(r'\\([0-7]{3})', lambda match: chr(int(match[1], 8)), value)


class SharedStorage:
    def __init__(self, root, storage_id, source='', mountinfo='/proc/self/mountinfo'):
        if not re.fullmatch(r'[A-Za-z0-9_-]{8,80}', storage_id):
            raise ValueError('Invalid shared storage identifier')
        self.root = Path(root).absolute()
        self.storage_id, self.source, self.mountinfo = storage_id, source, Path(mountinfo)

    def check(self):
        if self.source:
            matches = []
            for line in self.mountinfo.read_text().splitlines():
                left, right = line.split(' - ', 1)
                before, after = left.split(), right.split()
                if unescape_mount(before[4]) == str(self.root):
                    matches.append((after[0], unescape_mount(after[1]), before[5] + ',' + ','.join(after[2:])))
            if (len(matches) != 1 or matches[0][0] not in ('nfs', 'nfs4')
                    or matches[0][1] != self.source or 'vers=4' not in matches[0][2]
                    or 'hard' not in matches[0][2].split(',')
                    or any(option in matches[0][2].split(',') for option in ('soft', 'softerr', 'nolock', 'local_lock=all', 'local_lock=flock', 'local_lock=posix'))):
                raise OSError('Shared NFSv4 mount unavailable or unsafe; refusing local fallback')
        if (self.root / '.les-storage-id').read_text().strip() != self.storage_id:
            raise OSError('Wrong shared storage identity')

    @contextmanager
    def lock(self, identifier, check):
        import fcntl  # Linux agents only; flock is propagated by NFSv4.
        if type(identifier) is not int or not 0 <= identifier < 2**63:
            raise ValueError('Invalid video ID')
        self.check()
        directory = self.root / '.locks'
        directory.mkdir(mode=0o700, exist_ok=True)
        with (directory / f'{identifier}.lock').open('a+b') as stream:
            while True:
                check()
                try:
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    time.sleep(.25)
            try:
                self.check()
                check()
                yield
            finally:
                fcntl.flock(stream, fcntl.LOCK_UN)


def from_environment(root):
    storage_id = os.environ.get('LES_SHARED_STORAGE_ID', '')
    if not storage_id:
        return None
    return SharedStorage(root, storage_id, os.environ.get('LES_NFS_SOURCE', ''))

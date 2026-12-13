"""Copy verified completed videos into shared storage, never overwrite conflicts."""
import argparse
import json
import os
from pathlib import Path
import shutil
import tempfile
from .media import atomic_json, digest
from .shared_storage import SharedStorage


def migrate(source, destination, storage_id, nfs_source=''):
    source, destination = Path(source).resolve(), Path(destination).resolve()
    if source == destination or source.is_relative_to(destination) or destination.is_relative_to(source):
        raise ValueError('Source and destination must be separate directories')
    guard = SharedStorage(destination, storage_id, nfs_source)
    guard.check()
    copied = skipped = 0
    for metadata in sorted(source.glob('*/*/metadata.json')):
        identifier = metadata.parent.name
        if not identifier.isdigit() or metadata.parent.parent.name != identifier[:3]:
            continue
        data = json.loads(metadata.read_text(encoding='utf-8'))
        original = metadata.with_name('video.mp4')
        if not original.is_file() or not data.get('sha256'):
            continue
        checksum = digest(original)
        if data.get('external_id') != int(identifier) or checksum != data['sha256']:
            raise ValueError(f'Source checksum/ID mismatch: {identifier}')
        with guard.lock(int(identifier), guard.check):
            directory = destination / identifier[:3] / identifier
            directory.mkdir(parents=True, exist_ok=True)
            target = directory / 'video.mp4'
            if target.exists():
                if digest(target) != checksum:
                    raise ValueError(f'Conflicting video {identifier}: neither file was overwritten')
                skipped += 1
            else:
                fd, temporary = tempfile.mkstemp(prefix='.migration-', dir=directory)
                try:
                    with os.fdopen(fd, 'wb') as output, original.open('rb') as incoming:
                        shutil.copyfileobj(incoming, output, 1024 * 1024)
                        output.flush()
                        os.fsync(output.fileno())
                    if digest(Path(temporary)) != checksum:
                        raise ValueError(f'Copy verification failed: {identifier}')
                    guard.check()
                    os.replace(temporary, target)
                    copied += 1
                finally:
                    Path(temporary).unlink(missing_ok=True)
            atomic_json(directory / 'metadata.json', {**data, 'local_path': str(target),
                        'size': target.stat().st_size, 'sha256': checksum})
            print(f'ID {identifier}: verified', flush=True)
    return {'copied': copied, 'already_present': skipped}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True)
    parser.add_argument('--destination', required=True)
    parser.add_argument('--storage-id', required=True)
    parser.add_argument('--nfs-source', required=True)
    args = parser.parse_args()
    print(json.dumps(migrate(args.source, args.destination, args.storage_id, args.nfs_source)))

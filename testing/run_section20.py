"""Run isolated Linux acceptance suites and retain exact outputs and exit codes."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--file-mib', type=int, default=512)
    args = parser.parse_args()
    if sys.platform != 'linux' or not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        parser.error('Run in Linux/WSL with ffmpeg and ffprobe installed')
    if not 1 <= args.file_mib <= 4096:
        parser.error('--file-mib must be 1..4096')
    repo = Path(__file__).resolve().parents[1]
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    output = repo/'testing'/'evidence'/f'section20-{stamp}'
    output.mkdir(parents=True)
    suites = {
        'coordinator': ['coordinator/manage.py', 'test', 'API', '--settings=testing.django_settings', '--noinput', '-v', '2'],
        'agent': ['-m', 'unittest', 'discover', '-s', 'agent', '-t', '.', '-v'],
        'transport-hls': ['-m', 'unittest', 'testing.test_load_transport', 'testing.test_real_hls', '-v'],
    }
    report = {'utc': stamp, 'python': sys.version, 'platform': platform.platform(),
              'database': 'isolated SQLite (not production PostgreSQL)', 'file_mib': args.file_mib, 'suites': {}}
    with tempfile.TemporaryDirectory(prefix='les-test-config-') as temp:
        env = {**os.environ, 'PYTHONPATH': str(repo), 'LES_DB_CONFIG': str(Path(temp)/'absent.json'),
               'LES_DB_BACKEND': 'sqlite', 'LES_TEST_FILE_MIB': str(args.file_mib), 'PYTHONUNBUFFERED': '1'}
        for name, command in suites.items():
            print(f'Running {name}; log: {output / (name + ".log")}', flush=True)
            started = time.monotonic()
            with (output/f'{name}.log').open('w', encoding='utf-8') as log:
                try:
                    result = subprocess.run([sys.executable, *command], cwd=repo, env=env,
                                            stdout=log, stderr=subprocess.STDOUT, timeout=1800)
                    code = result.returncode
                except subprocess.TimeoutExpired:
                    code = 124
                    log.write('\nSUITE TIMEOUT\n')
            report['suites'][name] = {'exit_code': code, 'seconds': round(time.monotonic()-started, 3), 'command': command}
            (output/'summary.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
            print(f'{name}: exit={code}', flush=True)
    print(f'Evidence: {output}', flush=True)
    return int(any(s['exit_code'] for s in report['suites'].values()))


if __name__ == '__main__':
    raise SystemExit(main())

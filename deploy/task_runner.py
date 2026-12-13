"""Task Scheduler entry point with bounded UTF-8 logs and preserved exit codes."""
import argparse
import ipaddress
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import subprocess


def command(component, repo, address):
    python = str(repo / '.venv/Scripts/python.exe')
    if component in ('Django', 'HTTPS'):
        ipaddress.IPv4Address(address)
        script = 'start-django.ps1' if component == 'Django' else 'start-proxy.ps1'
        return [str(Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'),
                '-NoProfile', '-WindowStyle', 'Hidden', '-File', str(repo / 'deploy/https' / script),
                '-WindowsIP', address]
    return [python, str(repo / 'coordinator/manage.py')] + (
        ['backup_state', '--keep', '14'] if component == 'Backup' else
        ['run_agent_deployments', '--loop'] if component == 'Automation' else
        ['recover_leases', '--loop'])


def run(component, repo, address):
    directory = repo / '.local/task-logs'
    directory.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(directory / f'{component}.log', maxBytes=5 * 1024**2,
                                  backupCount=2, encoding='utf-8')
    handler.setFormatter(logging.Formatter('%(asctime)s %(message)s'))
    logger = logging.getLogger('les.task.' + component)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.addHandler(handler)
    try:
        logger.info('Starting %s', component)
        with subprocess.Popen(command(component, repo, address), cwd=repo,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as process:
            while True:
                output = process.stdout.readline(65536)
                if not output:
                    break
                logger.info('%s', output.decode('utf-8', errors='replace').rstrip())
            code = process.wait()
        logger.info('Exit code: %s', code)
        return code
    except (OSError, ValueError):
        logger.error('Unable to start component; check executable paths, permissions and Windows IP.')
        return 1
    finally:
        logger.removeHandler(handler)
        handler.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('component', choices=('Django', 'HTTPS', 'Recovery', 'Automation', 'Backup'))
    parser.add_argument('--windows-ip', default='')
    args = parser.parse_args()
    raise SystemExit(run(args.component, Path(__file__).resolve().parent.parent, args.windows_ip))

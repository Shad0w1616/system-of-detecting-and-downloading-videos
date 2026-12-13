from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import sys
from deploy.task_runner import command, run


class TaskRunnerTests(TestCase):
    def test_exit_code_and_both_streams_are_preserved(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            args = [sys.executable, '-c', 'import sys; print("stdout-ok"); print("stderr-ok", file=sys.stderr); sys.exit(7)']
            with patch('deploy.task_runner.command', return_value=args):
                self.assertEqual(run('Backup', root, ''), 7)
            text = (root / '.local/task-logs/Backup.log').read_text(encoding='utf-8')
            self.assertIn('stdout-ok', text)
            self.assertIn('stderr-ok', text)
            self.assertIn('Exit code: 7', text)

    def test_paths_are_separate_arguments(self):
        with patch.dict('os.environ', {'SystemRoot': 'C:/Windows'}):
            args = command('HTTPS', Path('C:/project with spaces'), '192.168.0.103')
        self.assertIn(str(Path('C:/project with spaces/deploy/https/start-proxy.ps1')), args)
        self.assertEqual(args[-2:], ['-WindowsIP', '192.168.0.103'])

    def test_large_output_rotates_during_run(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            args = [sys.executable, '-c', 'print("x" * (6 * 1024 * 1024))']
            with patch('deploy.task_runner.command', return_value=args):
                self.assertEqual(run('Backup', root, ''), 0)
            self.assertTrue((root / '.local/task-logs/Backup.log.1').exists())
            self.assertLess((root / '.local/task-logs/Backup.log').stat().st_size, 5 * 1024**2)

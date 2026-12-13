"""Run only the tests that can operate without the full LES runtime."""
import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]


class DisabledRuntimeTests(unittest.TestCase):
    def test_application_entrypoints_stop_before_startup(self):
        for command in (
            ["coordinator/manage.py", "runserver"],
            ["-m", "agent"],
            ["deploy/compose/entry.py", "init"],
        ):
            with self.subTest(command=command):
                result = subprocess.run(
                    [sys.executable, *command], cwd=ROOT, capture_output=True,
                    text=True, timeout=10, check=False,
                    env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                )
                self.assertEqual(result.returncode, 1)
                self.assertIn("Runtime is disabled", result.stderr)


def load_tests(loader, tests, _pattern):
    for module in ("agent.test_attempt_journal", "agent.test_telemetry", "agent.test_url_policy"):
        tests.addTests(loader.loadTestsFromName(module))
    return tests

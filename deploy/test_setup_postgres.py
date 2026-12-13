import importlib.util
from pathlib import Path
import unittest
import psycopg

spec = importlib.util.spec_from_file_location('les_setup_postgres', Path(__file__).with_name('setup-postgres.py'))
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)


class SafeDiagnosticsTests(unittest.TestCase):
    def test_authentication_failure_never_echoes_password(self):
        error = psycopg.OperationalError('password authentication failed: password=SECRET_TEST')
        message = setup.safe_error(error)
        self.assertIn('rejected authentication', message)
        self.assertNotIn('SECRET_TEST', message)

    def test_sqlstate_and_permission_errors(self):
        message = setup.safe_error(psycopg.errors.InsufficientPrivilege('SQL password SECRET_TEST'))
        self.assertIn('42501', message)
        self.assertNotIn('SECRET_TEST', message)
        self.assertIn('Windows denied', setup.safe_error(PermissionError('SECRET_TEST')))

    def test_connection_timeout_and_unknown_errors_are_safe(self):
        self.assertIn('timed out', setup.safe_error(psycopg.errors.ConnectionTimeout('SECRET_TEST')))
        self.assertNotIn('SECRET_TEST', setup.safe_error(psycopg.OperationalError('SECRET_TEST')))


if __name__ == '__main__':
    unittest.main()

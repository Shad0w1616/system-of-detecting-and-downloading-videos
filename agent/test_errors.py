import errno
import socket
import ssl
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import URLError
from .errors import io_error_code
from .media import Downloader


class DiagnosticTests(unittest.TestCase):
    def test_distinguishes_dns_network_and_storage(self):
        for exc, code in [
            (URLError(socket.gaierror(socket.EAI_AGAIN, 'private host')), 'DNS_RESOLUTION_FAILED'),
            (URLError(TimeoutError()), 'NETWORK_TIMEOUT'),
            (OSError(errno.ENOSPC, 'private path'), 'STORAGE_FULL'),
            (PermissionError(errno.EACCES, 'private path'), 'STORAGE_PERMISSION_DENIED'),
            (OSError(errno.ENETUNREACH, 'private host'), 'NETWORK_UNREACHABLE'),
            (ssl.SSLCertVerificationError(), 'TLS_CERTIFICATE_ERROR'),
        ]:
            with self.subTest(code=code):
                self.assertEqual(io_error_code(exc), code)

    def test_dns_failure_is_reported_without_sensitive_message(self):
        with tempfile.TemporaryDirectory() as root:
            downloader = Downloader(root, '', '', threading.Event(), retries=0)
            error = URLError(socket.gaierror(socket.EAI_AGAIN, 'https://private/?token=secret'))
            with patch('agent.media.urlopen', side_effect=error), self.assertLogs('agent.media', level='WARNING') as logs:
                result = downloader.process(42)
            self.assertEqual(result['error_code'], 'DNS_RESOLUTION_FAILED')
            self.assertEqual(result['attempts'][0]['error_code'], 'DNS_RESOLUTION_FAILED')
            self.assertNotIn('secret', str(logs.output))

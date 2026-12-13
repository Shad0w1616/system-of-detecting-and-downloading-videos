from unittest.mock import patch
from django.core.management import call_command
from django.test import SimpleTestCase


class ServingTests(SimpleTestCase):
    def test_asgi_binds_only_loopback_and_trusts_local_proxy(self):
        with patch('uvicorn.run') as serve:
            call_command('serve_coordinator', port=8098, threads=12)
        self.assertEqual(serve.call_args.kwargs['host'], '127.0.0.1')
        self.assertEqual(serve.call_args.kwargs['port'], 8098)
        self.assertEqual(serve.call_args.kwargs['forwarded_allow_ips'], '127.0.0.1')
        self.assertEqual(serve.call_args.kwargs['workers'], 1)
        self.assertEqual(serve.call_args.kwargs['ws_max_size'], 8192)

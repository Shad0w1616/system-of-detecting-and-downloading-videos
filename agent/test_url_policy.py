import socket
import unittest
from .url_policy import validate_external_url


def resolver(*addresses):
    def resolve(host, port, type=None):
        return [(socket.AF_INET6 if ':' in address else socket.AF_INET, socket.SOCK_STREAM, 6, '',
                 (address, port, 0, 0) if ':' in address else (address, port)) for address in addresses]
    return resolve


class URLPolicyTests(unittest.TestCase):
    def test_public_dns_answer_is_allowed(self):
        parsed = validate_external_url('https://media.example/video.m3u8?signature=x',
                                       resolver=resolver('93.184.216.34'))
        self.assertEqual(parsed.hostname, 'media.example')

    def test_private_or_mixed_dns_answer_is_rejected(self):
        for answers in (('192.168.56.1',), ('93.184.216.34', '10.0.0.1'), ('::1',)):
            with self.subTest(answers=answers), self.assertRaises(ValueError):
                validate_external_url('https://media.example/video', resolver=resolver(*answers))

    def test_credentials_and_non_http_schemes_are_rejected_before_dns(self):
        for url in ('file:///etc/passwd', 'https://user:secret@example.org/video'):
            with self.assertRaises(ValueError):
                validate_external_url(url, resolver=lambda *args, **kwargs: self.fail('DNS must not run'))

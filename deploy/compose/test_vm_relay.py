import http.client
import threading
import unittest
from http.server import ThreadingHTTPServer
from ipaddress import IPv4Network

from deploy.compose.vm_relay import Relay


class RelayAuthorizationTests(unittest.TestCase):
    def test_denies_missing_secret_and_targets_outside_vm_network(self):
        with ThreadingHTTPServer(('127.0.0.1', 0), Relay) as server:
            server.secret = 'Bearer test-service-key'
            server.targets = {}
            server.subnet = IPv4Network('192.0.2.0/24')
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                for headers, target, status in [
                    ({}, '192.0.2.103:22', 407),
                    ({'Proxy-Authorization': server.secret}, '8.8.8.8:22', 403),
                    ({'Proxy-Authorization': server.secret}, '192.0.2.103:5432', 403),
                    ({'Proxy-Authorization': server.secret}, 'localhost:22', 403),
                ]:
                    connection = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=2)
                    connection.request('CONNECT', target, headers=headers)
                    response = connection.getresponse()
                    self.assertEqual(response.status, status)
                    response.read()
                    connection.close()
            finally:
                server.shutdown()
                thread.join(timeout=2)

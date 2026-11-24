"""The guard rejects real transports while allowing isolated local services."""
import socket
import unittest

from support.network_guard import NetworkGuard, UnmockedExternalService


class NetworkIsolationTests(unittest.TestCase):
    def setUp(self):
        self.attempts = []
        self.guard = NetworkGuard(self.attempts.append)

    def test_external_dns_connect_and_udp_fail_before_transport(self):
        for event, arguments in (("socket.connect", (None, ("203.0.113.5", 443))),
                                 ("socket.sendto", (None, b"data", ("203.0.113.5", 443)))):
            with self.assertRaises(UnmockedExternalService):
                self.guard.audit(event, arguments)
        with self.assertRaises(UnmockedExternalService):
            self.guard.resolve(lambda *a: self.fail("Must reject before DNS"), "provider.example", 443)
        self.assertEqual(len(self.attempts), 3)

    def test_only_declared_services_loopback_and_their_resolved_addresses_are_allowed(self):
        for host, port in (("localhost", 5000), ("127.0.0.1", 8000), ("::1", 5000), ("dynamodb", 8000), ("api-lambda", 5000)):
            self.guard.check(host, port)
        resolved = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("172.20.0.2", 8000))]
        self.assertEqual(self.guard.resolve(lambda *args: resolved, "dynamodb", 8000), resolved)
        self.guard.check("172.20.0.2", 8000)
        with self.assertRaises(UnmockedExternalService):
            self.guard.check("172.20.0.2", 443)
        with self.assertRaises(UnmockedExternalService):
            self.guard.check("dynamodb", 443)
        self.guard.audit("socket.connect", (None, "/tmp/local.sock"))

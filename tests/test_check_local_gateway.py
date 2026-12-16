import errno
import http.client
import runpy
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

probe = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts" / "check-local-gateway.py"))["probe"]


class GatewayProbeTests(unittest.TestCase):
    def setUp(self):
        factory = patch.object(http.client, "HTTPConnection")
        self.addCleanup(factory.stop)
        self.factory = factory.start()
        self.connection = self.factory.return_value

    def test_refused(self):
        self.connection.request.side_effect = ConnectionRefusedError(errno.ECONNREFUSED, "refused")
        self.assertEqual(probe(8123), ("ECONNREFUSED; no connection accepted from this environment", False))
        self.connection.close.assert_called_once()

    def test_health_does_not_claim_inference(self):
        self.connection.getresponse.return_value = Mock(status=200)
        message, ok = probe(8125)
        self.assertTrue(ok)
        self.assertIn("inference not tested", message)
        self.factory.assert_called_once_with("127.0.0.1", 8125, timeout=2.0)
        self.connection.request.assert_called_once_with("GET", "/healthz")
        self.connection.close.assert_called_once()

    def test_429_does_not_retry(self):
        self.connection.getresponse.return_value = Mock(status=429)
        message, ok = probe(8123)
        self.assertFalse(ok)
        self.assertIn("HTTP 429", message)
        self.connection.request.assert_called_once()
        self.connection.close.assert_called_once()

    def test_503(self):
        self.connection.getresponse.return_value = Mock(status=503)
        self.assertEqual(probe(8123), ("HTTP 503; endpoint reachable but check did not succeed", False))

    def test_timeout(self):
        self.connection.getresponse.side_effect = TimeoutError()
        self.assertEqual(probe(8123), ("timed out", False))
        self.connection.close.assert_called_once()

    def test_invalid_http(self):
        self.connection.getresponse.side_effect = http.client.BadStatusLine("not HTTP")
        self.assertEqual(probe(8123), ("invalid HTTP response (BadStatusLine)", False))
        self.connection.close.assert_called_once()

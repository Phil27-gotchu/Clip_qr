"""Offline readiness checks against temporary loopback share servers."""

import http.client
import importlib.machinery
import importlib.util
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]


def load_module(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


lan = load_module("clipqr_lan_ready", ROOT / "clipqr_lan.py")
backend = load_module("clipqr_ready_backend", ROOT / "clipqr")


class LanReadyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.file = Path(temporary.name) / "fixture.bin"
        self.file.write_bytes(b"loopback fixture")
        self.server = backend.ShareServer("127.0.0.1", self.file, self.file.stat().st_size, "application/octet-stream")
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def test_share_token_ready_and_head_sends_no_body(self):
        lan.verify_local_share(self.server.share_url, self.file.stat().st_size)
        self.assertEqual(urlsplit(self.server.share_url).hostname, "127.0.0.1")

    def test_nonmatching_path_rejected(self):
        url = self.server.share_url.rsplit("/", 1)[0] + "/not-the-token"
        with self.assertRaisesRegex(OSError, "HTTP 404"):
            lan.verify_local_share(url, self.file.stat().st_size)

    def test_invalid_address_rejected_without_connecting(self):
        for url in ("https://127.0.0.1/token", "http://example.invalid/token", "http://127.0.0.1/"):
            with self.subTest(url=url), self.assertRaisesRegex(OSError, "invalid HTTP/IP address"):
                lan.verify_local_share(url, 1)

    def test_stopped_server_reports_connectivity_error(self):
        self.server.shutdown()
        with self.assertRaisesRegex(OSError, "Could not reach the local share"):
            lan.verify_local_share(self.server.share_url, self.file.stat().st_size)

    def test_refusal_is_readable_and_connection_is_closed(self):
        connection = unittest.mock.Mock()
        connection.request.side_effect = ConnectionRefusedError("refused")
        with patch.object(http.client, "HTTPConnection", return_value=connection):
            with self.assertRaisesRegex(OSError, "Could not reach the local share.*refused"):
                lan.verify_local_share(self.server.share_url, self.file.stat().st_size)
        connection.close.assert_called_once()

    def test_wrong_length_rejected(self):
        size = self.file.stat().st_size
        with self.assertRaisesRegex(OSError, f"expected {size - 1} bytes"):
            lan.verify_local_share(self.server.share_url, size - 1)

    def test_share_server_bind_does_not_wait_for_reverse_dns(self):
        def slow_getfqdn(name=""):
            time.sleep(2)
            return name or "localhost"

        with patch.object(socket, "getfqdn", side_effect=slow_getfqdn):
            started = time.monotonic()
            server = backend.ShareServer(
                "127.0.0.1", self.file, self.file.stat().st_size, "application/octet-stream"
            )
            elapsed = time.monotonic() - started
        self.addCleanup(server.server_close)
        self.assertLess(elapsed, 1.0)
        self.assertEqual(server.server_address[0], "127.0.0.1")
        self.assertGreater(server.server_port, 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        lan.verify_local_share(server.share_url, self.file.stat().st_size)


if __name__ == "__main__":
    unittest.main()
